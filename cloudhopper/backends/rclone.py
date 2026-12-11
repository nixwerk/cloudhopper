"""Safe asyncio subprocess boundary for the installed rclone executable."""

from __future__ import annotations

import asyncio
import json
import shutil
from collections.abc import Awaitable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable

from cloudhopper.models import Entry, Location, TransferPlan


class RcloneError(RuntimeError):
    def __init__(self, message: str, *, returncode: int | None = None) -> None:
        super().__init__(message)
        self.returncode = returncode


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

    async def run(self, *args: str, timeout: float | None = None) -> RcloneResult:
        process = await asyncio.create_subprocess_exec(
            *self._argv(*args),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(
                process.communicate(), timeout=timeout
            )
        except asyncio.TimeoutError:
            process.terminate()
            try:
                await asyncio.wait_for(process.wait(), timeout=3.0)
            except asyncio.TimeoutError:
                process.kill()
                await process.wait()
            raise RcloneError(f"rclone timed out while running: {args[0]}") from None
        return RcloneResult(
            returncode=process.returncode or 0,
            stdout=stdout.decode("utf-8", errors="replace"),
            stderr=stderr.decode("utf-8", errors="replace"),
        )

    async def version(self) -> str:
        result = await self.run("version", timeout=10)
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

    async def list_remotes(self) -> list[str]:
        # Prefer modern machine-readable output, with a compatibility fallback.
        result = await self.run("listremotes", "--json", timeout=20)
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
        fallback = await self.run("listremotes", timeout=20)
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

    async def list_entries(self, location: Location) -> list[Entry]:
        if location.kind != "rclone":
            raise ValueError("Rclone remote listing requires a remote Location")
        result = await self.run(
            "lsjson", location.as_rclone_arg(), "--no-mimetype", timeout=60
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
    ) -> None:
        """Execute one explicit copy plan without shell interpolation or deletion."""

        if status_callback is not None:
            maybe = status_callback(plan.summary)
            if asyncio.iscoroutine(maybe):
                await maybe

        process = await asyncio.create_subprocess_exec(
            *self._argv(
                "copyto",
                plan.source.as_rclone_arg(),
                plan.destination.as_rclone_arg(),
                "--stats",
                "1s",
                "--stats-one-line",
                "--stats-log-level",
                "NOTICE",
            ),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )

        assert process.stderr is not None
        recent = ""
        while True:
            line = await process.stderr.readline()
            if not line:
                break
            text = line.decode("utf-8", errors="replace").strip()
            if text:
                recent = text
                if status_callback is not None:
                    maybe = status_callback(text)
                    if asyncio.iscoroutine(maybe):
                        await maybe
        stdout = b""
        if process.stdout is not None:
            stdout = await process.stdout.read()
        returncode = await process.wait()
        if returncode != 0:
            diagnostic = recent or stdout.decode("utf-8", errors="replace").strip()
            raise RcloneError(
                diagnostic or "rclone copyto failed", returncode=returncode
            )
