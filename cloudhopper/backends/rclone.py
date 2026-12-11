"""Safe asyncio subprocess boundary for the installed rclone executable."""

from __future__ import annotations

import asyncio
import inspect
import json
import os
import shutil
import tempfile
from collections.abc import Awaitable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable

from cloudhopper.models import Entry, Location, TransferPlan


class RcloneError(RuntimeError):
    def __init__(self, message: str, *, returncode: int | None = None) -> None:
        super().__init__(message)
        self.returncode = returncode


class RcloneCancelledError(RcloneError):
    """The active rclone process was terminated on request."""


@dataclass(frozen=True)
class RcloneResult:
    returncode: int
    stdout: str
    stderr: str


StatusCallback = Callable[[str], Awaitable[None] | None]


class RcloneRunner:
    def __init__(
        self, executable: str = "rclone", config_path: Path | None = None
    ) -> None:
        self.executable = executable
        self.config_path = config_path
        self._active_process: asyncio.subprocess.Process | None = None
        self._process_lock = asyncio.Lock()
        self._cancel_requested = False

    @property
    def active_process(self) -> asyncio.subprocess.Process | None:
        return self._active_process

    async def cancel(self, *, grace_period: float = 3.0) -> bool:
        async with self._process_lock:
            process = self._active_process
            if process is None or process.returncode is not None:
                return False
            self._cancel_requested = True
        await self._terminate_process(process, grace_period)
        return True

    async def _spawn(
        self, *args: str, extra_env: Mapping[str, str] | None = None
    ) -> asyncio.subprocess.Process:
        environment = os.environ.copy()
        if extra_env is not None:
            environment.update(extra_env)
        async with self._process_lock:
            if self._active_process is not None:
                raise RcloneError("an rclone command is already active")
            process = await asyncio.create_subprocess_exec(
                *self._argv(*args),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=environment,
            )
            self._active_process = process
            self._cancel_requested = False
        return process

    async def _finish_process(self, process: asyncio.subprocess.Process) -> bool:
        async with self._process_lock:
            if self._active_process is not process:
                return False
            cancelled = self._cancel_requested
            self._active_process = None
            self._cancel_requested = False
            return cancelled

    @staticmethod
    async def _terminate_process(
        process: asyncio.subprocess.Process, grace_period: float
    ) -> None:
        if process.returncode is not None:
            return
        try:
            process.terminate()
        except ProcessLookupError:
            pass
        try:
            await asyncio.wait_for(process.wait(), timeout=grace_period)
        except asyncio.TimeoutError:
            if process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
                await process.wait()

    @staticmethod
    async def _drain_process(
        process: asyncio.subprocess.Process,
    ) -> tuple[bytes, bytes]:
        stdout, stderr = await asyncio.gather(
            process.stdout.read()
            if process.stdout is not None
            else asyncio.sleep(0, result=b""),
            process.stderr.read()
            if process.stderr is not None
            else asyncio.sleep(0, result=b""),
        )
        await process.wait()
        return stdout, stderr

    @staticmethod
    def _redaction_values(extra_env: Mapping[str, str] | None) -> tuple[str, ...]:
        secret_markers = ("TOKEN", "PASSWORD", "SECRET", "CREDENTIAL", "API_KEY")
        values = [
            value
            for key, value in (extra_env or {}).items()
            if any(marker in key.upper() for marker in secret_markers)
        ]
        values.extend(
            value
            for key, value in os.environ.items()
            if any(marker in key.upper() for marker in secret_markers)
        )
        return tuple(
            sorted({value for value in values if value}, key=len, reverse=True)
        )

    @staticmethod
    def _redact_text(text: str, values: tuple[str, ...]) -> str:
        for value in values:
            text = text.replace(value, "[redacted]")
        return text

    def resolved_executable(self) -> str | None:
        explicit = Path(self.executable).expanduser()
        if explicit.parent != Path(".") or explicit.is_absolute():
            return str(explicit) if explicit.is_file() else None
        return shutil.which(self.executable)

    def _argv(self, *args: str) -> list[str]:
        executable = self.resolved_executable()
        if executable is None:
            raise RcloneError(f"rclone executable not found: {self.executable}")
        argv = [executable]
        if self.config_path is not None:
            argv += ["--config", str(self.config_path)]
        argv.extend(args)
        return argv

    async def run(
        self,
        *args: str,
        timeout: float | None = None,
        extra_env: Mapping[str, str] | None = None,
    ) -> RcloneResult:
        redactions = self._redaction_values(extra_env)
        process = await self._spawn(*args, extra_env=extra_env)
        communication = asyncio.create_task(process.communicate())
        command = args[0] if args else "command"
        try:
            if timeout is None:
                stdout, stderr = await asyncio.shield(communication)
            else:
                stdout, stderr = await asyncio.wait_for(
                    asyncio.shield(communication), timeout=timeout
                )
        except asyncio.TimeoutError:
            await self._terminate_process(process, 3.0)
            try:
                await communication
            finally:
                await self._finish_process(process)
            raise RcloneError(f"rclone timed out while running: {command}") from None
        except asyncio.CancelledError:
            await self._terminate_process(process, 3.0)
            try:
                await asyncio.shield(communication)
            finally:
                returncode = process.returncode
                await self._finish_process(process)
            raise RcloneCancelledError(
                "rclone operation cancelled", returncode=returncode
            ) from None
        except Exception:
            try:
                await self._terminate_process(process, 3.0)
                await asyncio.shield(communication)
            finally:
                await self._finish_process(process)
            raise

        if await self._finish_process(process):
            raise RcloneCancelledError(
                "rclone operation cancelled", returncode=process.returncode
            )
        return RcloneResult(
            returncode=process.returncode or 0,
            stdout=self._redact_text(
                stdout.decode("utf-8", errors="replace"), redactions
            ),
            stderr=self._redact_text(
                stderr.decode("utf-8", errors="replace"), redactions
            ),
        )

    async def version(self, *, extra_env: Mapping[str, str] | None = None) -> str:
        result = await self.run("version", timeout=10, extra_env=extra_env)
        if result.returncode != 0:
            raise RcloneError(
                result.stderr.strip() or "rclone version failed",
                returncode=result.returncode,
            )
        return (
            result.stdout.splitlines()[0]
            if result.stdout
            else "rclone (unknown version)"
        )

    async def list_remotes(
        self, *, extra_env: Mapping[str, str] | None = None
    ) -> list[str]:
        # Prefer modern machine-readable output, with a compatibility fallback.
        result = await self.run(
            "listremotes", "--json", timeout=20, extra_env=extra_env
        )
        if result.returncode == 0:
            try:
                payload = json.loads(result.stdout)
                if isinstance(payload, list):
                    names: list[str] = []
                    for item in payload:
                        if isinstance(item, dict):
                            name = item.get("Name") or item.get("name")
                        else:
                            name = item
                        if isinstance(name, str):
                            names.append(name.rstrip(":"))
                    return sorted(set(names), key=str.casefold)
            except json.JSONDecodeError:
                pass
        fallback = await self.run("listremotes", timeout=20, extra_env=extra_env)
        if fallback.returncode != 0:
            raise RcloneError(
                fallback.stderr.strip() or "rclone listremotes failed",
                returncode=fallback.returncode,
            )
        return sorted(
            {
                line.strip().rstrip(":")
                for line in fallback.stdout.splitlines()
                if line.strip()
            },
            key=str.casefold,
        )

    async def list_entries(
        self, location: Location, *, extra_env: Mapping[str, str] | None = None
    ) -> list[Entry]:
        if location.kind != "rclone":
            raise ValueError("Rclone remote listing requires a remote Location")
        result = await self.run(
            "lsjson",
            location.as_rclone_arg(),
            "--no-mimetype",
            timeout=60,
            extra_env=extra_env,
        )
        if result.returncode != 0:
            raise RcloneError(
                result.stderr.strip() or "rclone lsjson failed",
                returncode=result.returncode,
            )
        try:
            payload = json.loads(result.stdout)
        except json.JSONDecodeError as exc:
            raise RcloneError("rclone lsjson returned malformed JSON") from exc
        if not isinstance(payload, list):
            raise RcloneError("rclone lsjson returned an unexpected payload")

        entries: list[Entry] = []
        for item in payload:
            if not isinstance(item, dict) or not isinstance(item.get("Name"), str):
                continue
            modified = None
            raw_modified = item.get("ModTime")
            if isinstance(raw_modified, str) and raw_modified:
                try:
                    modified = datetime.fromisoformat(
                        raw_modified.replace("Z", "+00:00")
                    )
                except ValueError:
                    modified = None
            raw_size = item.get("Size")
            size = (
                raw_size
                if isinstance(raw_size, int) and not item.get("IsDir")
                else None
            )
            provider_id = item.get("ID") if isinstance(item.get("ID"), str) else None
            entries.append(
                Entry(
                    name=item["Name"],
                    is_dir=bool(item.get("IsDir")),
                    size=size,
                    modified=modified,
                    provider_id=provider_id,
                )
            )
        entries.sort(key=lambda entry: (not entry.is_dir, entry.name.casefold()))
        return entries

    async def copy(
        self,
        plan: TransferPlan,
        *,
        status_callback: StatusCallback | None = None,
        extra_env: Mapping[str, str] | None = None,
    ) -> None:
        """Execute one explicit copy plan without shell interpolation or deletion."""
        await self._copy_command(
            "copyto",
            plan.source.as_rclone_arg(),
            plan.destination.as_rclone_arg(),
            "--stats",
            "1s",
            "--stats-one-line",
            "--stats-log-level",
            "NOTICE",
            summary=plan.summary,
            status_callback=status_callback,
            extra_env=extra_env,
        )

    async def copy_selected_tree(
        self,
        source_root: Path,
        destination: str,
        relative_paths: Sequence[str],
        *,
        status_callback: StatusCallback | None = None,
        extra_env: Mapping[str, str] | None = None,
    ) -> RcloneResult:
        """Copy only selected source-relative paths using a private NUL manifest."""
        source_root = Path(source_root)
        if not source_root.is_absolute():
            raise ValueError("selected-tree source root must be absolute")
        if not destination or "\x00" in destination:
            raise ValueError("selected-tree destination must be non-empty")
        paths = self._validate_manifest_paths(relative_paths)
        if not paths:
            return RcloneResult(0, "", "")

        manifest_path = self._write_manifest(paths)
        try:
            return await self._copy_command(
                "copy",
                str(source_root),
                destination,
                "--files-from0",
                str(manifest_path),
                "--ignore-times",
                "--stats",
                "1s",
                "--stats-one-line",
                "--stats-log-level",
                "NOTICE",
                summary=f"Copy {len(paths)} selected files to {destination}",
                status_callback=status_callback,
                extra_env=extra_env,
            )
        finally:
            manifest_path.unlink(missing_ok=True)

    @staticmethod
    def _validate_manifest_paths(paths: Sequence[str]) -> tuple[str, ...]:
        if isinstance(paths, (str, bytes)):
            raise TypeError("selected paths must be a sequence of relative paths")
        validated = tuple(paths)
        for path in validated:
            if not isinstance(path, str) or not path or "\x00" in path:
                raise ValueError("selected path must be a non-empty string")
            if path.startswith("/") or any(
                part in {"", ".", ".."} for part in path.split("/")
            ):
                raise ValueError("selected path must be a safe relative path")
        return validated

    @staticmethod
    def _write_manifest(paths: Sequence[str]) -> Path:
        manifest_path: Path | None = None
        complete = False
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb",
                prefix="cloudhopper-",
                suffix=".files0",
                delete=False,
            ) as manifest:
                manifest_path = Path(manifest.name)
                os.chmod(manifest_path, 0o600)
                for path in paths:
                    manifest.write(os.fsencode(path))
                    manifest.write(b"\x00")
            complete = True
        finally:
            if not complete and manifest_path is not None:
                manifest_path.unlink(missing_ok=True)
        if manifest_path is None:
            raise RuntimeError("could not create selected-tree manifest")
        return manifest_path

    async def _copy_command(
        self,
        *args: str,
        summary: str,
        status_callback: StatusCallback | None,
        extra_env: Mapping[str, str] | None,
    ) -> RcloneResult:
        redactions = self._redaction_values(extra_env)
        if status_callback is not None:
            maybe = status_callback(self._redact_text(summary, redactions))
            if inspect.isawaitable(maybe):
                await maybe

        process = await self._spawn(*args, extra_env=extra_env)
        recent = ""
        stdout = b""
        try:
            assert process.stderr is not None
            while True:
                line = await process.stderr.readline()
                if not line:
                    break
                text = self._redact_text(
                    line.decode("utf-8", errors="replace").strip(), redactions
                )
                if text:
                    recent = text
                    if status_callback is not None:
                        maybe = status_callback(text)
                        if inspect.isawaitable(maybe):
                            await maybe
            if process.stdout is not None:
                stdout = await process.stdout.read()
            returncode = await process.wait()
        except asyncio.CancelledError:
            await self._terminate_process(process, 3.0)
            await self._drain_process(process)
            returncode = process.returncode
            await self._finish_process(process)
            raise RcloneCancelledError(
                "rclone copy cancelled", returncode=returncode
            ) from None
        except Exception:
            await self._terminate_process(process, 3.0)
            await self._drain_process(process)
            await self._finish_process(process)
            raise

        if await self._finish_process(process):
            raise RcloneCancelledError("rclone copy cancelled", returncode=returncode)
        stdout_text = self._redact_text(
            stdout.decode("utf-8", errors="replace"), redactions
        )
        if returncode != 0:
            diagnostic = recent or stdout_text.strip()
            raise RcloneError(diagnostic or "rclone copy failed", returncode=returncode)
        return RcloneResult(returncode, stdout_text, recent)
