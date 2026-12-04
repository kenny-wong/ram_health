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

    def test_keeps_each_process_path(self):
        p = proc(1, "Ollama", 10, name="ollama.exe")
        p["path"] = r"C:\Programs\Ollama\ollama.exe"
        a = model.group_apps([p, proc(2, "Ollama", 5)])[0]
        self.assertEqual([q["path"] for q in a["procs"]], [p["path"], ""])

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


class TilesTest(unittest.TestCase):
    def windows(self):
        return {"ram": 32 * GiB, "used": 23 * GiB, "available": 8 * GiB,
                "swap": {"used": 9 * GiB, "total": 48 * GiB},
                "demand": {"needed": 75 * GiB, "ram": 32 * GiB, "limit": 80 * GiB},
                "stats": [{"key": "commit", "label": "Committed", "bytes": 75 * GiB, "hint": "of a limit"},
                          {"key": "standby", "label": "Standby cache", "bytes": 6 * GiB, "hint": ""},
                          {"key": "pools", "label": "Kernel pools", "bytes": 2 * GiB + 512 * MiB, "hint": "",
                           "paged": 1 * GiB + 100 * MiB, "nonpaged": 1 * GiB + 412 * MiB}]}

    def test_size_matches_the_page(self):
        self.assertEqual([model.size(b) for b in (0, 640 * MiB, GiB, int(8.21 * GiB), 48 * GiB, int(23.5 * GiB))],
                         ["0 MB", "640 MB", "1 GB", "8.21 GB", "48 GB", "23.5 GB"])

    def test_every_windows_tile_has_a_tip(self):
        tiles = model.tiles("windows", self.windows())
        self.assertEqual([t["key"] for t in tiles], ["used", "available", "swap", "commit", "standby", "pools"])
        self.assertTrue(all(t["tip"] for t in tiles))
        self.assertEqual(tiles[0]["hint"], "72% of the RAM")
        self.assertEqual((tiles[2]["label"], tiles[2]["hint"]), ("Page file used", "of 48 GB"))

    def test_windows_tips_carry_this_pcs_figures(self):
        tip = {t["key"]: t["tip"] for t in model.tiles("windows", self.windows())}
        self.assertIn("RAM (32 GB) + page file (48 GB) = 80 GB", tip["commit"])
        self.assertIn("48 GB is set aside on disk and 9 GB holds data", tip["swap"])
        self.assertIn("Task Manager doesn't show", tip["swap"])
        self.assertIn("Paged pool (1.1 GB in RAM)", tip["pools"])
        self.assertIn("Non-paged pool (1.4 GB)", tip["pools"])

    def test_every_mac_tile_has_a_tip(self):
        s = {"ram": 16 * GiB, "used": 12 * GiB, "available": 4 * GiB, "swap": {"used": GiB, "total": 2 * GiB},
             "demand": {"compressed_original": 3 * GiB},
             "stats": [{"key": "wired", "label": "Wired (kernel)", "bytes": 2 * GiB},
                       {"key": "compressed", "label": "Compressed", "bytes": GiB, "hint": ""}]}
        tiles = model.tiles("mac", s)
        self.assertEqual(tiles[2]["label"], "Swap used")
        self.assertTrue(all(t["tip"] for t in tiles))
        self.assertIn("1 GB of RAM holds 3 GB of program memory", tiles[-1]["tip"])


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


def avail(values, every=10):
    """History points with these available-RAM figures, `every` seconds apart."""
    return [{"t": i * every, "available": v} for i, v in enumerate(values)]


class TimeToPagingTest(unittest.TestCase):
    def test_steady_is_none(self):
        self.assertIsNone(model.time_to_paging(avail([8 * GiB] * 30), GiB))

    def test_falling_gives_the_minutes_left(self):
        # falls 100 MB every 10 s = 600 MB a minute; 6 GB above the mark is about 10 minutes
        pts = avail([7 * GiB + 3000 * MiB - i * 100 * MiB for i in range(31)])
        left = pts[-1]["available"] - GiB
        self.assertAlmostEqual(model.time_to_paging(pts, GiB), left / (10 * MiB), delta=1)

    def test_already_there_is_zero(self):
        self.assertEqual(model.time_to_paging(avail([GiB // 2]), GiB), 0)

    def test_needs_half_a_minute_of_points(self):
        self.assertIsNone(model.time_to_paging(avail([5 * GiB, 4 * GiB]), GiB))

    def test_rising_is_none(self):
        self.assertIsNone(model.time_to_paging(avail([GiB * 2 + i * 50 * MiB for i in range(30)]), GiB))

    def test_only_the_window_counts(self):
        # an old fall followed by five steady minutes is not falling now
        pts = avail([20 * GiB - i * GiB for i in range(10)] + [10 * GiB] * 31)
        self.assertIsNone(model.time_to_paging(pts, GiB))


class PagingBarsTest(unittest.TestCase):
    def test_differences_of_the_counters(self):
        pts = [{"t": 0, "swapouts": 100, "swapins": 0}, {"t": 10, "swapouts": 150, "swapins": 30},
               {"t": 20, "swapouts": 150, "swapins": 31}]
        self.assertEqual(model.paging_bars(pts), [{"t": 10, "out": 50, "in": 30}, {"t": 20, "out": 0, "in": 1}])

    def test_a_reset_counter_is_not_negative(self):
        pts = [{"t": 0, "swapouts": 900}, {"t": 10, "swapouts": 5}]
        self.assertEqual(model.paging_bars(pts), [{"t": 10, "out": 0, "in": 0}])

    def test_old_points_without_counters(self):
        self.assertEqual(model.paging_bars([{"t": 0}, {"t": 10}]), [{"t": 10, "out": 0, "in": 0}])

    def test_summary_counts_minutes_with_paging(self):
        bars = [{"t": 60, "out": 20 * MiB, "in": 0}, {"t": 70, "out": 9 * MiB, "in": MiB},
                {"t": 200, "out": MiB, "in": 0}, {"t": 300, "out": 50 * MiB, "in": 0}]
        s = model.paging_summary(bars)
        self.assertEqual(s["minutes"], 2)       # 60-70 is one minute, 300 another; 1 MB at 200 is not paging
        self.assertEqual(s["last"], 300)
        self.assertEqual(s["out"], 80 * MiB)
        self.assertEqual(s["in"], MiB)

    def test_summary_of_a_quiet_hour(self):
        self.assertEqual(model.paging_summary([{"t": 10, "out": 0, "in": 0}])["last"], None)


RAM = 32 * GiB


def paging(written=0, read=0, available=12 * GiB, platform="windows", level="normal", points=None, exact=False):
    return model.paging(platform, written, read, available, RAM, pressure(level, "available"),
                        points if points is not None else avail([available] * 3), exact)


class PagingTest(unittest.TestCase):
    def test_calm_says_how_much_room_is_left(self):
        p = paging(available=12 * GiB)
        self.assertEqual(p["state"], "calm")
        self.assertEqual(p["at"], int(RAM * 0.10))
        self.assertEqual(p["headroom"], 12 * GiB - int(RAM * 0.10))
        self.assertIn("page file", p["detail"])

    def test_writing_now(self):
        p = paging(written=200 * MiB)
        self.assertEqual(p["state"], "now")
        self.assertIn("200 MB", p["detail"])

    def test_a_little_writing_is_not_paging(self):
        self.assertEqual(paging(written=10 * MiB)["state"], "calm")

    def test_windows_reads_with_plenty_of_ram_are_programs_loading(self):
        self.assertEqual(paging(read=500 * MiB, available=12 * GiB)["state"], "calm")

    def test_windows_reads_while_ram_is_short_are_paging(self):
        self.assertEqual(paging(read=500 * MiB, available=2 * GiB)["state"], "reading")

    def test_mac_reads_count_on_their_own(self):
        p = paging(read=500 * MiB, platform="mac", exact=True)
        self.assertEqual(p["state"], "reading")
        self.assertIn("swap", p["title"])

    def test_short_of_ram_is_about_to_page(self):
        p = paging(available=2 * GiB)
        self.assertEqual(p["state"], "soon")
        self.assertEqual(p["headroom"], 0)

    def test_close_to_the_mark(self):
        self.assertEqual(paging(available=4 * GiB)["state"], "soon")   # under 15% of 32 GB

    def test_falling_fast_is_soon_with_minutes(self):
        pts = avail([12 * GiB - i * 300 * MiB for i in range(31)])   # 1.8 GB a minute
        p = paging(available=pts[-1]["available"], points=pts)
        self.assertEqual(p["state"], "soon")
        self.assertIn("min", p["detail"])
        self.assertLess(p["eta"], model.SOON)

    def test_falling_slowly_stays_calm(self):
        pts = avail([20 * GiB - i * 5 * MiB for i in range(31)])
        self.assertEqual(paging(available=pts[-1]["available"], points=pts)["state"], "calm")

    def test_mac_goes_by_the_kernels_pressure(self):
        self.assertEqual(paging(platform="mac", available=GiB // 4, exact=True)["state"], "calm")
        p = paging(platform="mac", level="warning", exact=True)
        self.assertEqual(p["state"], "soon")
        self.assertIsNone(p["headroom"])

    def test_writing_wins_over_everything(self):
        self.assertEqual(paging(written=GiB, read=GiB, available=GiB)["state"], "now")


class PagingAlertsTest(unittest.TestCase):
    def run_states(self, states, every=3, quiet=600):
        a = model.PagingAlerts(quiet=quiet)
        return a, [a.update(i * every, st, "T", "B") for i, st in enumerate(states)]

    def test_one_alert_when_paging_starts(self):
        a, out = self.run_states(["calm", "soon", "now", "now", "reading", "now"])
        self.assertEqual([o["id"] if o else None for o in out], [None, None, 1, None, None, None])
        self.assertEqual(a.last["state"], "now")

    def test_soon_is_no_alert(self):
        a, out = self.run_states(["soon"] * 5)
        self.assertEqual(out, [None] * 5)
        self.assertIsNone(a.last)

    def test_stopping_and_starting_again_soon_is_one_episode(self):
        a, out = self.run_states(["now", "calm", "calm", "now"], every=60)
        self.assertEqual([bool(o) for o in out], [True, False, False, False])

    def test_a_new_alert_after_a_quiet_spell(self):
        a = model.PagingAlerts(quiet=600)
        self.assertTrue(a.update(0, "now", "T", "B"))
        self.assertIsNone(a.update(500, "calm", "T", "B"))
        self.assertIsNone(a.update(599, "now", "T", "B"))     # paged 599 s after the last paging: same episode
        self.assertEqual(a.update(1300, "reading", "T", "B")["id"], 2)

    def test_alert_text_names_the_largest_apps(self):
        p = {"state": "now", "written": 300 * MiB, "read": 0}
        apps = [{"name": "Small", "in_ram": MiB}, {"name": "Big", "in_ram": 4 * GiB}, {"name": "Mid", "in_ram": GiB},
                {"name": "Tiny", "in_ram": 0}]
        title, body = model.alert_text("windows", p, apps, "in_ram")
        self.assertEqual(title, "Paging to disk started")
        self.assertIn("300 MB written to the page file", body)
        self.assertIn("Largest: Big 4 GB, Mid 1 GB, Small 1 MB.", body)

    def test_alert_text_for_reads_and_macs(self):
        title, body = model.alert_text("mac", {"state": "reading", "written": 0, "read": 80 * MiB}, [], "mem")
        self.assertEqual(title, "Reading memory back from swap")
        self.assertIn("80 MB read back", body)
        self.assertNotIn("Largest", body)


if __name__ == "__main__":
    unittest.main()
