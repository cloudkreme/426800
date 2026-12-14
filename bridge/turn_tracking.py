from dataclasses import dataclass, field

from vision import ink_signature, signatures_differ

AUTO_SCAN_DELAY = .02
AUTO_SCAN_INTERVAL = .04
AUTO_SCAN_WINDOW = 1.20
AUTO_SCAN_ATTEMPTS = 7


@dataclass
class ObservedTurn:
    source: str
    snapshots: list = field(default_factory=list)
    opening: list = field(default_factory=list)
    manual_prefix: str = ""
    auto_prefix: str = ""
    auto_candidate: str = ""
    auto_candidate_conf: float = 0.0
    auto_attempts: int = 0
    auto_last_scan: float = float("-inf")
    reacquired_at: float | None = None
    last_strike: int = -1
    strike_count: int = 0
    signature: tuple | None = None
    clock_seconds: float | None = None
    timed_out: bool = False

    @property
    def prefix(self):
        return self.manual_prefix or self.auto_prefix

    def record_auto_prefix(self, prefix, confidence=1.0, prev_prefix=""):
        if self.prefix:
            return False
        if prefix and confidence >= .94 and prev_prefix and prefix != prev_prefix:
            self.auto_prefix = prefix
            return True
        if prefix and self.auto_candidate == prefix:
            self.auto_prefix = prefix
            return True
        self.auto_candidate = prefix
        self.auto_candidate_conf = confidence if prefix else 0.0
        return False

    def record_clock(self, seconds):
        previous = self.clock_seconds
        self.clock_seconds = seconds
        if seconds <= .15 and previous is not None and seconds <= previous <= 1.5:
            self.timed_out = True

    def add(self, snapshot):
        if snapshot is None:
            return
        signature = ink_signature(snapshot.norm_gray)
        if not signatures_differ(self.signature, signature):
            self.snapshots[-1].duration_ms = (snapshot.ts - self.snapshots[-1].ts) * 1000
            return
        # Bubble crops are usually views into a full Roblox frame. Own only the
        # pixels we retain, after filtering out unchanged frames.
        if snapshot.raw_bgr is not None and not snapshot.raw_bgr.flags.owndata:
            snapshot.raw_bgr = snapshot.raw_bgr.copy()
        self.signature = signature
        if len(self.opening) < 14:
            self.opening.append(snapshot)
        if len(self.snapshots) >= 72:
            del self.snapshots[4]
            if self.last_strike >= 4:
                self.last_strike -= 1
        self.snapshots.append(snapshot)


class TurnTracker:
    """Keep capture and turn decisions independent of recognized text."""

    def __init__(self):
        self.active = None
        self.candidate = None
        self.candidate_frames = 0
        self.previous = None
        self.handoff_at = 0.0
        self.last_local = float("-inf")
        self.last_visible = float("-inf")
        self.last_prefix = ""
        self.next_scan = None

    def observe(self, now, source, snapshot):
        if source == "local":
            self.last_local = now
        if source == "opponent" and now - self.last_local < .24:
            source = None
        if source is None:
            self.candidate = None
            self.candidate_frames = 0
            return
        gap = now - self.last_visible
        self.last_visible = now
        if self.active is not None and self.active.source == source:
            if gap >= .65 and self.active.prefix:
                self.active.reacquired_at = now
                self.active.auto_attempts = 0
                self.active.auto_candidate = ""
            self.candidate = None
            self.candidate_frames = 0
            self.active.add(snapshot)
            return
        if self.candidate is None or self.candidate.source != source:
            self.candidate = ObservedTurn(source)
            self.candidate_frames = 0
        self.candidate_frames += 1
        self.candidate.add(snapshot)
        if self.candidate_frames >= 2:
            if (self.active is not None and not self.active.prefix
                    and self.active.auto_candidate and self.active.auto_candidate_conf >= .94):
                self.active.auto_prefix = self.active.auto_candidate
            if self.active is not None and self.active.prefix:
                self.last_prefix = self.active.prefix
            self.previous = self.active
            self.active = self.candidate
            if self.next_scan is not None:
                prefix, scanned_at = self.next_scan
                if not self.active.manual_prefix and now - scanned_at <= 1.20:
                    self.active.manual_prefix = prefix
                self.next_scan = None
            self.candidate = None
            self.handoff_at = now

    def scan(self, prefix, visible_source, now, force_override=False):
        """Hold a changed prompt until the next turn becomes visible (or override on manual rescan)."""
        if self.candidate is not None and self.candidate.source == visible_source:
            self.candidate.manual_prefix = prefix
            return "current"
        if self.active is None or self.active.source != visible_source:
            self.next_scan = (prefix, now)
            return "next"
        if force_override:
            self.active.manual_prefix = prefix
            self.last_prefix = prefix
            return "current"
        if self.active.manual_prefix and self.active.manual_prefix != prefix:
            self.next_scan = (prefix, now)
            return "next"
        self.active.manual_prefix = prefix
        return "current"

    def begin_auto_scan(self, now, visible_source):
        turn = self.active
        start = turn.reacquired_at if turn and turn.reacquired_at is not None else self.handoff_at
        if (turn is None or (visible_source is not None and turn.source != visible_source)
                or self.candidate is not None
                or (turn.prefix and turn.reacquired_at is None) or turn.auto_attempts >= AUTO_SCAN_ATTEMPTS
                or not AUTO_SCAN_DELAY <= now - start <= AUTO_SCAN_WINDOW
                or now - turn.auto_last_scan < AUTO_SCAN_INTERVAL):
            return None
        turn.auto_attempts += 1
        turn.auto_last_scan = now
        return turn

    def finish_auto_scan(self, turn, prefix, visible_source, now, confidence=1.0):
        start = turn.reacquired_at if turn.reacquired_at is not None else self.handoff_at
        if (self.active is not turn or (visible_source is not None and visible_source != turn.source)
                or self.candidate is not None
                or now - start > AUTO_SCAN_WINDOW):
            return False
        if turn.reacquired_at is not None:
            fast_ok = bool(prefix and confidence >= .94 and prefix != turn.prefix)
            if not fast_ok and (not prefix or prefix != turn.auto_candidate):
                turn.auto_candidate = prefix
                turn.auto_candidate_conf = confidence if prefix else 0.0
                return False
            if prefix != turn.prefix:
                old_snaps = [s for s in turn.snapshots if s.ts < start]
                old_turn = ObservedTurn(
                    turn.source,
                    snapshots=old_snaps,
                    opening=list(turn.opening),
                    manual_prefix=turn.manual_prefix,
                    auto_prefix=turn.auto_prefix,
                    last_strike=min(turn.last_strike, len(old_snaps) - 1),
                    strike_count=turn.strike_count,
                    timed_out=turn.timed_out,
                )
                fresh = ObservedTurn(turn.source, auto_prefix=prefix)
                for snapshot in turn.snapshots:
                    if snapshot.ts >= start:
                        fresh.add(snapshot)
                self.last_prefix = turn.prefix or self.last_prefix
                self.previous = old_turn if old_snaps else None
                self.active = fresh
                self.handoff_at = start
                return True
            turn.reacquired_at = None
            return False
        ok = turn.record_auto_prefix(prefix, confidence, self.last_prefix)
        if ok:
            self.last_prefix = turn.prefix
        return ok

    def strike(self, count, visible_source):
        turn = self.active
        if turn is not None and turn.source == visible_source and count > turn.strike_count:
            turn.strike_count = count
            turn.last_strike = len(turn.snapshots) - 1
