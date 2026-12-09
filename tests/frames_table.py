"""The README's extra-frame table (offline simulation, not a test).

    python3 tests/frames_table.py

Each row: 3000 runs of the game's loop with and without the plugin; the game's
steps must be the same in both (checked here too). draw = the game's own draw
time per frame; the plugin's Python time comes on top, as measured on this
machine's CPython (not the game's PyPy)."""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import fakegame  # noqa: E402
from test_frames import Run, summary  # noqa: E402


def row(label, config='', n=3000, **kw):
    stock, ours = Run(config, frames=False), Run(config)
    try:
        stock.frames(n, **kw)
        ours.frames(n, **kw)
        same = stock.game.step_log == ours.game.step_log and stock.game.sent == ours.game.sent
        a, b = summary(stock), summary(ours)
        g = ours.game
        shown = g.shown[-2500:]
        gaps = sorted(y - x for x, y in zip(shown, shown[1:]))
        log = ours.game.step_log
        steps = (len(log) - 1) / ((log[-1][0] - log[0][0]) / 1000.0)
        print('%-34s %6.1f  %6.1f  %5.1f  %4.1f-%4.1f ms  %5.2f px  %3d %%  %s' % (
            label, a['fps'], b['fps'], steps, gaps[len(gaps) // 100], gaps[-len(gaps) // 100 - 1],
            b['max px off steady motion'], round(100 * b['repeats']),
            'same' if same else 'DIFFERENT'))
    finally:
        stock.close()
        ours.close()


if __name__ == '__main__':
    if not fakegame.have_cffi():
        sys.exit('needs cffi and the SBPE cdefs')
    print('OFFLINE SIMULATION. Timer: 1 ms Windows ticks. Present 0.1 ms with VSync off.')
    print('%-34s %6s  %6s  %5s  %-14s %8s  %5s  %s' % (
        '', 'stock', 'plugin', 'steps', 'frame gap p1-p99', 'off', 'rep', 'steps vs stock'))
    row('VSync off, draw 1.5 ms, fps_max 300', draw_ms=1.5)
    row('VSync off, draw 1.5 ms, fps_max 240', 'fps_max = 240\n', draw_ms=1.5)
    row('VSync off, draw 1.5 ms, fps_max 200', 'fps_max = 200\n', draw_ms=1.5)
    row('VSync off, draw 3 ms, fps_max 300', draw_ms=3.0)
    row('VSync off, draw 4.5 ms, fps_max 300', draw_ms=4.5)
    row('VSync off, draw 1.5 ms, fps_max 0', 'fps_max = 0\n', draw_ms=1.5)
    row('VSync 144 Hz, fps_max 300', draw_ms=1.5, vsync_ms=1000 / 144.0)
    row('VSync 60 Hz, fps_max 300', draw_ms=1.5, vsync_ms=1000 / 60.0)
    print('stock/plugin: frames/s; steps: steps/s (TimePasses) with the plugin; frame gap: time between '
          'frames on screen; off: largest px from steady motion; rep: frames repeating the last position')
