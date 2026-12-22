"""Diagnostic event log: raw readings around every time the ring lights up.

Pure logic plus a small file sink, no hardware imports, so it runs under
desktop pytest. Written to chase readings that go wrong in a cold garage,
where nobody is around with a laptop when it happens.

The output is CSV, one record per line, with the record type first. Times
are milliseconds since boot (the board has no real-time clock).

    B,<ms>,<stop_mm>,<temp_c>          boot
    E,<ms>,<event#>,<temp_c>           event start (the ring lit up)
    S,<ms>,<raw_mm>,<dist_mm>,<state>  one tick: raw sensor value, filtered
                                       distance, display state
    T,<ms>,<temp_c>                    temperature during an event
    X,<ms>,<event#>                    event end
    H,<ms>,<raw_mm>,<dist_mm>,<state>,<temp_c>   hourly heartbeat

An empty field means None: a failed read, no filtered distance, or no
temperature. raw_mm is logged exactly as the sensor reported it, including
zero and out-of-range values the filter discards.
"""

import os

import gauge

_DARK_STATES = (gauge.IDLE, gauge.SETTLED)


def _field(value):
    return "" if value is None else str(value)


class EventLog:
    """Decides what to record each tick and buffers it for a sink.

    An event starts when the display leaves IDLE/SETTLED and ends after
    post_roll_ticks consecutive dark ticks. The pre_roll ticks before the
    start are included, since what the sensor saw just before the ring lit
    up is the interesting part. Events log every tick for full_rate_ms, then
    every slow_every-th tick, so an event that never ends can't fill the
    flash; a state change is always logged regardless.
    """

    def __init__(self, sink, read_temp, pre_roll=15, post_roll_ticks=45,
                 full_rate_ms=120_000, slow_every=15, temp_every_ms=30_000,
                 heartbeat_ms=3_600_000, flush_bytes=4096):
        self._sink = sink
        self._read_temp = read_temp
        self._pre_roll_size = pre_roll
        self._post_roll_ticks = post_roll_ticks
        self._full_rate_ms = full_rate_ms
        self._slow_every = slow_every
        self._temp_every_ms = temp_every_ms
        self._heartbeat_ms = heartbeat_ms
        self._flush_bytes = flush_bytes

        self._buffer = []
        self._buffered = 0
        self._pre_roll = []
        self._events = 0
        self._in_event = False
        self._event_start = 0
        self._event_ticks = 0
        self._dark_ticks = 0
        self._last_state = None
        self._next_temp = 0
        self._next_heartbeat = None

    def boot(self, now_ms, stop_mm):
        """Record a boot, with the stored stop distance, and write it out."""
        self._add("B,%d,%s,%s\n" % (now_ms, _field(stop_mm),
                                    _field(self._read_temp())))
        self.flush()

    def tick(self, now_ms, raw_mm, distance_mm, state):
        """Feed one main-loop tick."""
        sample = "S,%d,%s,%s,%s\n" % (now_ms, _field(raw_mm),
                                      _field(distance_mm), state)
        lit = state not in _DARK_STATES

        if self._in_event:
            self._continue_event(now_ms, sample, state, lit)
        elif lit:
            self._start_event(now_ms, sample, state)
        elif self._pre_roll_size:
            self._pre_roll.append(sample)
            if len(self._pre_roll) > self._pre_roll_size:
                self._pre_roll.pop(0)

        if self._next_heartbeat is None:
            self._next_heartbeat = now_ms + self._heartbeat_ms
        elif now_ms >= self._next_heartbeat:
            self._next_heartbeat += self._heartbeat_ms
            self._add("H,%d,%s,%s,%s,%s\n" % (now_ms, _field(raw_mm),
                                              _field(distance_mm), state,
                                              _field(self._read_temp())))
            self.flush()

        if self._buffered >= self._flush_bytes:
            self.flush()

    def flush(self):
        """Hand everything buffered to the sink."""
        if self._buffer:
            text = "".join(self._buffer)
            self._buffer = []
            self._buffered = 0
            self._sink.write(text)

    def _start_event(self, now_ms, sample, state):
        self._events += 1
        self._in_event = True
        self._event_start = now_ms
        self._event_ticks = 0
        self._dark_ticks = 0
        self._last_state = state
        self._next_temp = now_ms + self._temp_every_ms
        self._add("E,%d,%d,%s\n" % (now_ms, self._events,
                                    _field(self._read_temp())))
        for line in self._pre_roll:
            self._add(line)
        self._pre_roll = []
        self._add(sample)

    def _continue_event(self, now_ms, sample, state, lit):
        self._event_ticks += 1
        self._dark_ticks = 0 if lit else self._dark_ticks + 1

        full_rate = (now_ms - self._event_start) <= self._full_rate_ms
        if (full_rate or state != self._last_state
                or self._event_ticks % self._slow_every == 0):
            self._add(sample)
        self._last_state = state

        if now_ms >= self._next_temp:
            self._next_temp += self._temp_every_ms
            self._add("T,%d,%s\n" % (now_ms, _field(self._read_temp())))

        if self._dark_ticks >= self._post_roll_ticks:
            self._add("X,%d,%d\n" % (now_ms, self._events))
            self._in_event = False
            self.flush()

    def _add(self, line):
        self._buffer.append(line)
        self._buffered += len(line)


class FileSink:
    """Appends to a file, stopping for good at max_bytes or on any OSError.

    The board's ring must keep working whatever happens to the log, so a
    write never raises. A read-only filesystem (the board was started with
    the drive writable from the computer instead; see boot.py), a full
    flash or a hard size cap all turn the sink off silently. On hitting the
    cap it leaves a "# log full" marker so a truncated log is not mistaken
    for a quiet one.
    """

    def __init__(self, path, max_bytes, opener=open):
        self._path = path
        self._max_bytes = max_bytes
        self._open = opener
        self.enabled = True
        try:
            self._size = os.stat(path)[6]
        except OSError:
            self._size = 0

    def write(self, text):
        if not self.enabled:
            return
        if self._size + len(text) > self._max_bytes:
            self.enabled = False
            self._append("# log full\n")
            return
        if self._append(text):
            self._size += len(text)
        else:
            self.enabled = False

    def _append(self, text):
        try:
            f = self._open(self._path, "a")
            try:
                f.write(text)
            finally:
                f.close()
            return True
        except OSError:
            return False
