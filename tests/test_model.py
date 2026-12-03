"""The platform-neutral parts: grouping into apps, the verdict, the swap rate and the history.
Run: python -m unittest"""
import unittest

from ramhealth import model

GiB = 1024 ** 3
MiB = 1024 ** 2


def proc(pid, app, mem, in_ram=None, out=None, name=None):
    return {"pid": pid, "app": app, "name": name or app.lower(), "mem": mem, "in_ram": in_ram, "out": out}


class GroupAppsTest(unittest.TestCase):
    def test_sums_processes_by_app_largest_first(self):
        apps = model.group_apps([proc(1, "Chrome", 300, 200, 100), proc(2, "Chrome", 100, 100, 0),
                                 proc(3, "Code", 500, 400, 100)])
        self.assertEqual([a["name"] for a in apps], ["Code", "Chrome"])
        chrome = apps[1]
        self.assertEqual((chrome["mem"], chrome["in_ram"], chrome["out"], chrome["processes"]), (400, 300, 100, 2))
        self.assertEqual([p["pid"] for p in chrome["procs"]], [1, 2])

    def test_unmeasured_app_stays_unmeasured(self):
        a = model.group_apps([proc(1, "WindowServer", 800)])[0]
        self.assertEqual((a["in_ram"], a["out"], a["unmeasured"], a["estimated"]), (0, 0, 800, 0))

    def test_unmeasured_processes_take_the_measured_share(self):
        # one measured process: 75% in RAM; the unmeasured 400 is split the same way and marked as estimated
        a = model.group_apps([proc(1, "Code", 400, 300, 100), proc(2, "Code", 400)])[0]
        self.assertEqual((a["in_ram"], a["out"], a["unmeasured"], a["estimated"]), (600, 200, 0, 400))

    def test_lists_only_the_largest_processes(self):
        a = model.group_apps([proc(i, "svchost", i) for i in range(1, 100)])[0]
        self.assertEqual(a["processes"], 99)
        self.assertEqual(len(a["procs"]), model.PROCS_PER_APP)
        self.assertEqual(a["procs"][0]["mem"], 99)

    def test_sum_apps(self):
        apps = model.group_apps([proc(1, "A", 10, 6, 4), proc(2, "B", 5)])
        t = model.sum_apps("All", apps)
        self.assertEqual((t["mem"], t["processes"], t["in_ram"], t["out"], t["unmeasured"]), (15, 2, 6, 4, 5))


class SplitTest(unittest.TestCase):
    def test_applies_the_measured_share_to_the_current_footprint(self):
        out = model.apply_split([proc(1, "A", 1000), proc(2, "B", 500)], {1: (300, 100)})
        self.assertEqual((out[0]["in_ram"], out[0]["out"]), (750, 250))
        self.assertIsNone(out[1]["in_ram"])


class SwapRateTest(unittest.TestCase):
    def test_needs_two_samples(self):
        self.assertIsNone(model.swapped_recently([(0, 100)]))

    def test_counts_the_window_only(self):
        samples = [(0, 0), (30, 1000), (70, 1500), (100, 1600)]
        self.assertEqual(model.swapped_recently(samples, window=60), 1600 - 1500)

    def test_slow_samples_use_the_one_before(self):
        self.assertEqual(model.swapped_recently([(0, 10), (200, 50)], window=60), 40)

    def test_a_reset_counter_is_not_negative(self):
        self.assertEqual(model.swapped_recently([(0, 500), (5, 10)]), 0)


def pressure(level="normal", why="kernel", detail=""):
    return {"level": level, "why": why, "detail": detail}


class VerdictTest(unittest.TestCase):
    def test_full_swap_alone_is_left_over_not_tight(self):
        verdict, _, leftover = model.verdict("mac", pressure(), 0, int(7.6 * GiB), 9 * GiB)
        self.assertEqual(verdict, "ok")
        self.assertEqual(leftover, int(7.6 * GiB))

    def test_small_swap_gives_no_note(self):
        self.assertEqual(model.verdict("mac", pressure(), 0, 200 * MiB, 9 * GiB)[2], 0)

    def test_swapping_now_is_tight(self):
        verdict, reason, leftover = model.verdict("mac", pressure(), 300 * MiB, 2 * GiB, 9 * GiB)
        self.assertEqual(verdict, "warning")
        self.assertIn("swapping", reason)
        self.assertEqual(leftover, 0)

    def test_swapping_into_nearly_full_swap_is_critical(self):
        self.assertEqual(model.verdict("mac", pressure(), 300 * MiB, int(8.5 * GiB), 9 * GiB)[0], "critical")

    def test_kernel_pressure_wins(self):
        self.assertEqual(model.verdict("mac", pressure("warning"), 0, 0, 0)[0], "warning")
        self.assertEqual(model.verdict("mac", pressure("critical"), 0, 0, 0)[0], "critical")

    def test_unknown_rate_is_not_swapping(self):
        self.assertEqual(model.verdict("mac", pressure(), None, 8 * GiB, 9 * GiB)[0], "ok")

    def test_windows_words(self):
        _, reason, _ = model.verdict("windows", pressure(why="available"), 300 * MiB, GiB, 10 * GiB)
        self.assertEqual(reason, "This PC is paging to disk now. Things will be slow.")

    def test_windows_commit_limit_is_named(self):
        verdict, reason, _ = model.verdict("windows", pressure("critical", "commit", "96% of the 32 GB limit committed"),
                                           0, 0, 0)
        self.assertEqual(verdict, "critical")
        self.assertIn("96% of the 32 GB limit", reason)

    def test_commit_warning_while_paging_names_both(self):
        verdict, reason, _ = model.verdict("windows", pressure("warning", "commit", "90% committed"),
                                           300 * MiB, GiB, 10 * GiB)
        self.assertEqual(verdict, "warning")
        self.assertIn("Most of the memory this PC can hand out is taken (90% committed)", reason)
        self.assertIn("paging to disk", reason)

    def test_low_available_warning(self):
        _, reason, _ = model.verdict("windows", pressure("warning", "available", "1 GB available"), 0, 0, 0)
        self.assertIn("Little memory is left (1 GB available)", reason)


class HistoryTest(unittest.TestCase):
    def apps(self, mem):
        return [{"name": "A", "in_ram": mem}, {"name": "tiny", "in_ram": MiB}]

    def test_keeps_one_point_per_interval(self):
        h = model.History(every=10)
        self.assertTrue(h.add(0, {"used": 1}, self.apps(100 * MiB), "in_ram"))
        self.assertFalse(h.add(5, {"used": 2}, self.apps(100 * MiB), "in_ram"))
        self.assertTrue(h.add(10, {"used": 3}, self.apps(200 * MiB), "in_ram"))
        self.assertEqual([p["used"] for p in h.points], [1, 3])
        self.assertEqual(h.trend("A"), [100 * MiB, 200 * MiB])
        self.assertEqual(h.trend("tiny"), [0, 0])   # under 10 MB is not kept

    def test_trend_keeps_the_peaks_when_cut_down(self):
        h = model.History(every=1, keep=1000)
        for t in range(120):
            h.add(t, {}, self.apps((500 if t == 37 else 100) * MiB), "in_ram")
        trend = h.trend("A", n=60)
        self.assertEqual(len(trend), 60)
        self.assertEqual(max(trend), 500 * MiB)

    def test_drops_the_oldest(self):
        h = model.History(every=1, keep=3)
        for t in range(5):
            h.add(t, {"used": t}, [], "in_ram")
        self.assertEqual([p["used"] for p in h.points], [2, 3, 4])


if __name__ == "__main__":
    unittest.main()
