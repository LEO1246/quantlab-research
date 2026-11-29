"""Synthetic sealed-partition contract with an externally trusted manifest.

The manifest is a separate, pre-written artefact: dates, panel digests and a ticket
id are read from it, never computed from the OOS panel. Without a valid ticket the
OOS area is never opened. One ticket can authorise exactly one evaluation, and a
failed evaluation still consumes it.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path


class PartitionError(Exception):
    pass


class SealedPartition:
    def __init__(self, root: Path, manifest_path: Path):
        self.root = Path(root).resolve()
        self.manifest_path = Path(manifest_path).resolve()
        self.state_path = self.root / "_auth" / "ticket.json"

    # ---- trusted manifest ---------------------------------------------------
    def manifest(self):
        if not self.manifest_path.is_file():
            raise PartitionError("trusted manifest is missing")
        manifest = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        for key in ("ticket_id", "is", "oos"):
            if key not in manifest:
                raise PartitionError(f"trusted manifest missing {key}")
        for key in ("first", "last", "sha256"):
            for area in ("is", "oos"):
                if key not in manifest[area]:
                    raise PartitionError(f"manifest {area} missing {key}")
        if manifest["is"]["last"] >= manifest["oos"]["first"]:
            raise PartitionError("IS and OOS date ranges overlap")
        return manifest

    # ---- access -------------------------------------------------------------
    def _area(self, relative: str, area: str) -> Path:
        if not isinstance(relative, str) or not relative.strip():
            raise PartitionError("path must be a non-empty string")
        parts = Path(relative).parts
        if Path(relative).is_absolute() or ".." in parts:
            raise PartitionError(f"path escapes the partition: {relative}")
        allowed = (self.root / area).resolve()
        target = (self.root / relative).resolve()
        if allowed == target or allowed not in target.parents:
            raise PartitionError(f"path is outside the {area} partition: {relative}")
        return target

    def read_is(self, relative="is/panel.json") -> bytes:
        return self._area(relative, "is").read_bytes()

    def read_oos(self, relative="oos/panel.json") -> bytes:
        # no general raw read: the OOS bytes are only opened inside a consumed evaluation
        raise PartitionError("OOS is not readable through the contract; use evaluate_once")

    def _read_oos_internal(self) -> bytes:
        return self._area("oos/panel.json", "oos").read_bytes()

    def _state(self):
        if not self.state_path.is_file():
            return {"status": "ISSUED"}
        return json.loads(self.state_path.read_text(encoding="utf-8"))

    def _claim_ticket(self, ticket_id: str) -> None:
        """Exclusive, persistent consumption marker created before any evaluation work."""
        marker = self.state_path.parent / "spent"
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = __import__("os").open(marker, __import__("os").O_CREAT | __import__("os").O_EXCL |
                                       __import__("os").O_WRONLY)
        except FileExistsError:
            raise PartitionError("the evaluation ticket is already consumed")
        with __import__("os").fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(ticket_id)
            handle.flush()
            __import__("os").fsync(handle.fileno())

    def _write(self, state):
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_name(self.state_path.name + ".tmp")
        fd = __import__("os").open(tmp, __import__("os").O_CREAT | __import__("os").O_EXCL |
                         __import__("os").O_WRONLY)
        with __import__("os").fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(state))
            handle.flush()
            __import__("os").fsync(handle.fileno())
        __import__("os").replace(tmp, self.state_path)

    def _digest(self, path: Path):
        if not path.is_file():
            return None
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def authorise(self, ticket_id: str, strategy_fingerprint: str) -> dict:
        manifest = self.manifest()
        state = self._state()
        if state.get("status") != "ISSUED":
            raise PartitionError("the ticket was already used or is invalid")
        if ticket_id != manifest["ticket_id"]:
            raise PartitionError("unknown ticket id")
        is_panel = self.root / "is" / "panel.json"
        is_sha = self._digest(is_panel)
        if is_sha != manifest["is"]["sha256"]:
            raise PartitionError("IS panel does not match the trusted manifest")
        sessions = json.loads(is_panel.read_text(encoding="utf-8")).get("sessions", [])
        if any(not (manifest["is"]["first"] <= day <= manifest["is"]["last"]) for day in sessions):
            raise PartitionError("IS panel contains dates outside the locked period")
        state = {"status": "AUTHORISED", "ticket_id": ticket_id,
                 "strategy": strategy_fingerprint,
                 "manifest_sha256": hashlib.sha256(self.manifest_path.read_bytes()).hexdigest(),
                 "is_sha256": is_sha,
                 "is_first": manifest["is"]["first"], "is_last": manifest["is"]["last"],
                 "oos_first": manifest["oos"]["first"], "oos_last": manifest["oos"]["last"],
                 "oos_expected": manifest["oos"]["sha256"]}
        self._write(state)
        return state

    def evaluate_once(self, strategy_fingerprint: str) -> dict:
        """Exclusive single evaluation bound to what was authorised.

        The ticket is claimed with an exclusive, persistent marker *before* any
        validation or read, so a concurrent or retried call cannot reuse it even if
        this attempt fails. The expected OOS digest and the manifest digest come from
        the stored authorisation, never from a manifest the caller may have swapped.
        """
        state = self._state()
        if state.get("status") != "AUTHORISED":
            raise PartitionError("no authorised ticket")
        self._claim_ticket(state.get("ticket_id", "unknown"))
        state["status"] = "SPENT"
        self._write(state)
        if state.get("strategy") != strategy_fingerprint:
            raise PartitionError("strategy fingerprint mismatch; ticket spent")
        if hashlib.sha256(self.manifest_path.read_bytes()).hexdigest() != state["manifest_sha256"]:
            raise PartitionError("trusted manifest changed after authorisation; ticket spent")
        blob = self._read_oos_internal()
        digest = hashlib.sha256(blob).hexdigest()
        if digest != state["oos_expected"]:
            raise PartitionError("OOS panel does not match the authorised digest")
        sessions = json.loads(blob.decode("utf-8")).get("sessions", [])
        if not sessions:
            raise PartitionError("OOS panel declares no sessions; ticket spent")
        if any(not (state["oos_first"] <= day <= state["oos_last"]) for day in sessions):
            raise PartitionError("OOS panel contains dates outside the locked period")
        return {"status": "EVALUATED", "oos_sha256": digest,
                "period": [state["oos_first"], state["oos_last"]],
                "physical_isolation": False,
                "note": "synthetic contract only; no OS-level isolation"}

    def claim_isolated(self):
        raise PartitionError("physical isolation is not established; refusing to claim it")
