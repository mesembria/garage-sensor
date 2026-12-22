"""Chooses who may write to the CIRCUITPY drive. Runs once, at power-up.

CircuitPython lets either the computer (over USB) or code.py write to the
drive, never both. code.py needs it for the diagnostic event log
(events.csv, see eventlog.py), so that is the default.

- Plugged in normally: code.py can write the log; the computer sees the
  drive read-only. You can still copy events.csv off it.
- Button held while plugging in: the computer can write (to update code),
  and logging is off for that boot.

Only a full power-up or reset runs this file. A soft reload (Ctrl-D, or
saving a file) keeps whatever mode the board booted in.
"""

import board
import digitalio
import storage

button = digitalio.DigitalInOut(board.D6)
button.direction = digitalio.Direction.INPUT
button.pull = digitalio.Pull.UP

if button.value:  # not held (the button pulls D6 to ground)
    storage.remount("/", readonly=False)

button.deinit()
