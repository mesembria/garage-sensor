import gauge
from eventlog import EventLog, FileSink


class ListSink:
    def __init__(self):
        self.writes = []

    def write(self, text):
        self.writes.append(text)

    @property
    def lines(self):
        return "".join(self.writes).splitlines()


class Temps:
    def __init__(self, value=-4):
        self.value = value
        self.calls = 0

    def __call__(self):
        self.calls += 1
        return self.value


TICK = 67  # ms, ~15Hz


def make(**kwargs):
    sink = ListSink()
    temps = Temps()
    log = EventLog(sink, temps, **kwargs)
    return log, sink, temps


def run(log, start_ms, readings, state, step=TICK):
    """Feed (raw, dist) pairs at a fixed state. Returns the next timestamp."""
    now = start_ms
    for raw, dist in readings:
        log.tick(now, raw, dist, state)
        now += step
    return now


def test_boot_writes_a_record_and_flushes_it():
    log, sink, temps = make()
    log.boot(0, 1000)
    assert sink.lines == ["B,0,1000,-4"]


def test_nothing_is_written_while_idle():
    log, sink, _ = make()
    run(log, 0, [(None, None)] * 100, gauge.IDLE)
    log.flush()
    assert sink.lines == []


def test_an_event_logs_samples_and_ends_after_the_post_roll():
    log, sink, _ = make(pre_roll=0, post_roll_ticks=2)
    now = run(log, 0, [(1500, 1500), (1450, 1450)], gauge.APPROACHING)
    run(log, now, [(None, None)] * 3, gauge.IDLE)
    assert sink.lines == [
        "E,0,1,-4",
        "S,0,1500,1500,approaching",
        "S,67,1450,1450,approaching",
        "S,134,,,idle",
        "S,201,,,idle",
        "X,201,1",
    ]


def test_the_event_end_flushes_without_an_explicit_flush():
    log, sink, _ = make(pre_roll=0, post_roll_ticks=1, flush_bytes=10_000)
    log.tick(0, 1000, 1000, gauge.ARRIVED)
    log.tick(67, 1000, 1000, gauge.SETTLED)
    assert sink.lines[-1] == "X,67,1"


def test_pre_roll_captures_ticks_before_the_event():
    log, sink, _ = make(pre_roll=2, post_roll_ticks=1)
    now = run(log, 0, [(5000, None), (4000, None), (3100, None)], gauge.IDLE)
    log.tick(now, 2900, 2900, gauge.APPROACHING)
    log.flush()
    assert sink.lines == [
        "E,201,1,-4",
        "S,67,4000,,idle",
        "S,134,3100,,idle",
        "S,201,2900,2900,approaching",
    ]


def test_settled_ends_an_event():
    log, sink, _ = make(pre_roll=0, post_roll_ticks=1)
    log.tick(0, 1000, 1000, gauge.ARRIVED)
    log.tick(67, 1000, 1000, gauge.SETTLED)
    log.tick(134, 1000, 1000, gauge.SETTLED)
    log.flush()
    assert sink.lines[-1] == "X,67,1"
    assert "S,134,1000,1000,settled" not in sink.lines


def test_activity_during_the_post_roll_continues_the_same_event():
    log, sink, _ = make(pre_roll=0, post_roll_ticks=3)
    log.tick(0, 1000, 1000, gauge.ARRIVED)
    log.tick(67, None, None, gauge.IDLE)
    log.tick(134, 1000, 1000, gauge.ARRIVED)
    log.flush()
    assert [l for l in sink.lines if l[0] in "EX"] == ["E,0,1,-4"]


def test_events_are_numbered():
    log, sink, _ = make(pre_roll=0, post_roll_ticks=1)
    log.tick(0, 1000, 1000, gauge.ARRIVED)
    log.tick(67, None, None, gauge.IDLE)
    log.tick(134, 1000, 1000, gauge.ARRIVED)
    log.tick(201, None, None, gauge.IDLE)
    assert [l for l in sink.lines if l[0] in "EX"] == [
        "E,0,1,-4", "X,67,1", "E,134,2,-4", "X,201,2"]


def test_temperature_is_read_periodically_during_an_event():
    log, sink, temps = make(pre_roll=0, temp_every_ms=200)
    run(log, 0, [(1000, 1000)] * 5, gauge.ARRIVED, step=100)
    log.flush()
    assert [l for l in sink.lines if l.startswith("T,")] == ["T,200,-4", "T,400,-4"]
    assert temps.calls == 3  # event start, 200ms, 400ms


def test_a_missing_temperature_is_logged_blank():
    log, sink, temps = make(pre_roll=0)
    temps.value = None
    log.tick(0, 1000, 1000, gauge.ARRIVED)
    log.flush()
    assert sink.lines[0] == "E,0,1,"


def test_long_events_drop_to_the_slow_rate():
    log, sink, _ = make(pre_roll=0, full_rate_ms=1000, slow_every=5,
                        temp_every_ms=10**9)
    run(log, 0, [(1000, 1000)] * 40, gauge.APPROACHING, step=100)
    log.flush()
    times = [int(l.split(",")[1]) for l in sink.lines if l.startswith("S,")]
    assert times[:11] == list(range(0, 1100, 100))
    assert times[11:] == [1500, 2000, 2500, 3000, 3500]


def test_state_changes_are_always_logged_at_the_slow_rate():
    log, sink, _ = make(pre_roll=0, full_rate_ms=0, slow_every=100,
                        temp_every_ms=10**9)
    log.tick(0, 1000, 1000, gauge.APPROACHING)
    log.tick(67, 980, 980, gauge.APPROACHING)
    log.tick(134, 970, 970, gauge.ARRIVED)
    log.flush()
    samples = [l for l in sink.lines if l.startswith("S,")]
    assert samples == ["S,0,1000,1000,approaching", "S,134,970,970,arrived"]


def test_heartbeat_is_written_hourly_even_while_idle():
    log, sink, _ = make(heartbeat_ms=1000)
    run(log, 0, [(5000, None)] * 32, gauge.IDLE, step=100)
    assert [l for l in sink.lines if l.startswith("H,")] == [
        "H,1000,5000,,idle,-4", "H,2000,5000,,idle,-4", "H,3000,5000,,idle,-4"]


def test_buffer_flushes_once_it_reaches_flush_bytes():
    log, sink, _ = make(pre_roll=0, flush_bytes=100, temp_every_ms=10**9)
    run(log, 0, [(1000, 1000)] * 3, gauge.ARRIVED)
    assert sink.writes == []
    run(log, 201, [(1000, 1000)] * 3, gauge.ARRIVED)
    assert len(sink.writes) == 1


def test_file_sink_appends(tmp_path):
    path = str(tmp_path / "events.csv")
    sink = FileSink(path, max_bytes=1000)
    sink.write("a\n")
    sink.write("b\n")
    with open(path) as f:
        assert f.read() == "a\nb\n"


def test_file_sink_stops_at_the_size_cap_with_a_marker(tmp_path):
    path = str(tmp_path / "events.csv")
    with open(path, "w") as f:
        f.write("x" * 90)
    sink = FileSink(path, max_bytes=100)
    sink.write("y" * 20)
    sink.write("z\n")
    with open(path) as f:
        assert f.read() == "x" * 90 + "# log full\n"
    assert sink.enabled is False


def test_file_sink_disables_itself_on_a_read_only_filesystem(tmp_path):
    def read_only(path, mode):
        raise OSError(30, "Read-only filesystem")

    sink = FileSink(str(tmp_path / "events.csv"), max_bytes=1000, opener=read_only)
    sink.write("a\n")
    assert sink.enabled is False
    sink.write("b\n")  # must not raise
