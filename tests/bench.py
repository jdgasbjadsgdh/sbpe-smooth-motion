"""Per-frame Python cost of the plugin (draw_begin + draw_end), on this
computer's Python and cffi over the fake world (not the game's 32-bit PyPy).

    python3 tests/bench.py            # 100 .. 3000 objects, 30 % of the server's moving
"""
import os
import statistics
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import fakegame  # noqa: E402


def bench(server, frames=3000, moving=0.3, vsync_ms=None):
    game = fakegame.Game(fakegame.build_ffi())
    fakegame.populate(game, server=server, players=4, per_player=10, mine=4, moving=moving)
    sbpe = fakegame.Sbpe(game)
    try:
        p = sbpe.plugin()
        p.clock = lambda: game.now_ms / 1000.0
        p.module_check = lambda: False
        p._settings_at = p._defer_at = -1e9
        cost = {True: [], False: []}
        timing = {}
        real = time.perf_counter
        begin, end = p.draw_begin, p.draw_end

        def draw_begin():
            t = real()
            begin()
            timing['b'] = real() - t

        def draw_end():
            t = real()
            end()
            timing['e'] = timing.get('e', 0.0) + real() - t
        p.draw_begin, p.draw_end = draw_begin, draw_end
        for i in range(frames):
            timing.clear()
            stepped, _ = game.frame(sbpe.mgr, vsync_ms=vsync_ms)
            if i >= 200:
                cost[stepped].append(1000.0 * (timing.get('b', 0.0) + timing.get('e', 0.0)))
        objects = len(game.motion)
        moved = sum(1 for m in game.motion.values() if m[3] or m[4])
        return objects, moved, cost, p.smoother.active
    finally:
        sbpe.close()


def main():
    import platform
    print('Python %s %s (%s), cffi over the fake world; ms per frame (draw_begin + draw_end)'
          % (platform.python_implementation(), platform.python_version(), platform.machine()))
    print('%8s %7s | %-24s | %-24s' % ('objects', 'moving', 'step frames mean / p99', 'between frames mean / p99'))
    for server in (100, 300, 1000, 3000):
        objects, moved, cost, active = bench(server)
        row = []
        for kind in (True, False):
            c = sorted(cost[kind])
            row.append('%.3f / %.3f' % (statistics.mean(c), c[int(len(c) * 0.99) - 1]))
        print('%8d %7d | %-24s | %-24s%s' % (objects, moved, row[0], row[1], '' if active else '  (idle!)'))


if __name__ == '__main__':
    main()
