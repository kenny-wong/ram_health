"""GPU memory and load from the counters' figures, and the macOS ioreg parser. Run: python -m unittest"""
import unittest

from ramhealth import gpu

GiB = 1024 ** 3
MiB = 1024 ** 2
CARD = "luid_0x00000000_0x0000FC42_phys_0"
SOFT = "luid_0x00000000_0x00010DD7_phys_0"


def pinst(pid, adapter=CARD):
    return f"pid_{pid}_{adapter}"


def einst(pid, eng, typ, adapter=CARD):
    return f"pid_{pid}_{adapter}_eng_{eng}_engtype_{typ}"


ADAPTERS = [
    {"key": "00000000_0000fc42", "name": "NVIDIA GeForce RTX 3090", "vendor": "NVIDIA",
     "dedicated_total": 24 * GiB, "shared_total": 16 * GiB, "software": False},
    {"key": "00000000_00010dd7", "name": "Microsoft Basic Render Driver", "vendor": "Microsoft",
     "dedicated_total": 0, "shared_total": 16 * GiB, "software": True},
]
OWNERS = {10: ("Google Chrome", "chrome.exe"), 11: ("Google Chrome", "chrome.exe"),
          20: ("Desktop Window Manager", "dwm.exe"), 30: ("Python", "python.exe")}


def view(**kw):
    args = {"adapters": ADAPTERS,
            "proc_mem": [(pinst(10), 300 * MiB), (pinst(11), 200 * MiB), (pinst(20), 2 * GiB),
                         (pinst(30), 6 * GiB), (pinst(10, SOFT), 0)],
            "proc_shared": [(pinst(10), 50 * MiB), (pinst(30), 10 * MiB)],
            "adapter_mem": [(CARD, 8 * GiB), (SOFT, 0)],
            "adapter_shared": [(CARD, 200 * MiB), (SOFT, 0)],
            "engines": [(einst(10, 0, "3D"), 10.0), (einst(11, 0, "3D"), 5.0), (einst(20, 0, "3D"), 3.0),
                        (einst(30, 2, "Compute_0"), 70.0), (einst(30, 4, "Copy"), 12.0),
                        (einst(10, 5, "VideoDecode"), 2.5), (einst(99, 0, "3D"), 0.0)],
            "owners": OWNERS}
    args.update(kw)
    return gpu.adapters_view(**args)


class ParseTest(unittest.TestCase):
    def test_process_instance(self):
        self.assertEqual(gpu.parse_instance("pid_1800_luid_0x00000000_0x0000FC42_phys_0"),
                         {"pid": 1800, "adapter": "00000000_0000fc42", "phys": 0, "engine": None, "type": None})

    def test_engine_instance(self):
        i = gpu.parse_instance("pid_4_luid_0x00000000_0x0000fc42_phys_0_eng_9_engtype_Copy")
        self.assertEqual((i["pid"], i["engine"], i["type"]), (4, 9, "Copy"))

    def test_other_names(self):
        self.assertIsNone(gpu.parse_instance("_Total"))
        self.assertEqual(gpu.parse_adapter(CARD), "00000000_0000fc42")
        self.assertIsNone(gpu.parse_adapter("chrome"))

    def test_luid_key_matches_dxgi(self):
        # DXGI gives the high half as a signed LONG
        self.assertEqual(gpu.luid_key(0, 0xFC42), "00000000_0000fc42")
        self.assertEqual(gpu.luid_key(-1, 1), "ffffffff_00000001")

    def test_engine_labels(self):
        self.assertEqual([gpu.engine_label(t) for t in ("3D", "VideoDecode", "Compute_0", "Cuda", "OFA_0", "")],
                         ["3D", "Video decode", "Compute 0", "CUDA", "OFA 0", "Other"])


class AdaptersTest(unittest.TestCase):
    def test_software_adapter_is_left_out(self):
        self.assertEqual([a["name"] for a in view()], ["NVIDIA GeForce RTX 3090"])

    def test_adapter_figures(self):
        a = view()[0]
        self.assertEqual((a["dedicated"], a["shared"], a["dedicated_total"]), (8 * GiB, 200 * MiB, 24 * GiB))
        self.assertFalse(a["integrated"])

    def test_load_is_the_busiest_engine_summed_over_processes(self):
        a = view()[0]
        self.assertEqual(a["load"], 70.0)
        self.assertEqual({e["label"]: e["load"] for e in a["engines"]},
                         {"Compute 0": 70.0, "3D": 18.0, "Copy": 12.0, "Video decode": 2.5})

    def test_apps_grouped_and_ordered_by_dedicated_memory(self):
        apps = view()[0]["apps"]
        self.assertEqual([g["name"] for g in apps], ["Python", "Desktop Window Manager", "Google Chrome"])
        chrome = apps[2]
        self.assertEqual((chrome["dedicated"], chrome["shared"], chrome["processes"]), (500 * MiB, 50 * MiB, 2))
        self.assertEqual(chrome["load"], 15.0)   # both processes on engine 0: 10 + 5
        self.assertEqual([p["pid"] for p in chrome["procs"]], [10, 11])
        self.assertEqual(apps[0]["load"], 70.0)

    def test_apps_may_add_up_past_the_card(self):
        a = view(adapter_mem=[(CARD, 4 * GiB)])[0]
        self.assertEqual(a["in_apps"], 8 * GiB + 500 * MiB)

    def test_ended_process_keeps_its_figures(self):
        apps = view(proc_mem=[(pinst(555), GiB)], proc_shared=[], engines=[])[0]["apps"]
        self.assertEqual(apps[0]["name"], "Process 555 (ended)")

    def test_idle_apps_are_left_out(self):
        names = [g["name"] for g in view(proc_mem=[(pinst(10), 0)], proc_shared=[], engines=[])[0]["apps"]]
        self.assertEqual(names, [])

    def test_without_dxgi_the_counters_still_show(self):
        a = view(adapters=[])[0]
        self.assertEqual((a["name"], a["dedicated_total"], a["dedicated"]), ("GPU", None, 8 * GiB))
        self.assertEqual(a["state"]["level"], "ok")

    def test_a_load_over_100_is_capped(self):
        a = view(engines=[(einst(10, 0, "3D"), 80.0), (einst(11, 0, "3D"), 60.0)])[0]
        self.assertEqual(a["load"], 100.0)

    def test_history_point_follows_the_main_card(self):
        self.assertEqual(gpu.history_point(view()), {"vram": 8 * GiB, "gpu_load": 70.0})
        self.assertEqual(gpu.history_point([]), {})


class StateTest(unittest.TestCase):
    def card(self, used, shared=0, total=24 * GiB):
        a = {"dedicated_total": total, "dedicated": used, "shared": shared, "integrated": total < gpu.INTEGRATED}
        return gpu.state(a)

    def test_room(self):
        s = self.card(8 * GiB)
        self.assertEqual(s["level"], "ok")
        self.assertIn("16 GB of the 24 GB on the card is free", s["detail"])

    def test_nearly_full(self):
        self.assertEqual(self.card(21 * GiB)["level"], "warning")

    def test_full_names_the_spill_into_ram(self):
        s = self.card(int(23.5 * GiB), shared=3 * GiB)
        self.assertEqual(s["level"], "critical")
        self.assertIn("shared memory in the RAM (3 GB there now)", s["detail"])

    def test_integrated_gpu_is_judged_by_shared_memory(self):
        s = self.card(100 * MiB, shared=2 * GiB, total=512 * MiB)
        self.assertEqual((s["level"], s["title"]), ("ok", "Works in shared memory"))


class TilesTest(unittest.TestCase):
    def test_every_tile_has_a_tip_with_this_cards_figures(self):
        a = view()[0]
        tips = {t["key"]: t for t in a["tiles"]}
        self.assertEqual(list(tips), ["gpu-dedicated", "gpu-shared", "gpu-load"])
        self.assertTrue(all(t["tip"] for t in a["tiles"]))
        self.assertIn("8 GB of the card's 24 GB", tips["gpu-dedicated"]["tip"])
        self.assertEqual(tips["gpu-dedicated"]["hint"], "of 24 GB on the card (33%)")
        self.assertIn("up to half the RAM (16 GB)", tips["gpu-shared"]["tip"])
        self.assertEqual(tips["gpu-load"]["pct"], 70.0)
        self.assertIn("Compute 0 70%", tips["gpu-load"]["tip"])


class IoregTest(unittest.TestCase):
    OUT = """+-o AGXAcceleratorG14X  <class AGXAcceleratorG14X, id 0x1000004b1, registered, matched, active, busy 0 (2 ms), retain 72>
    {
      "IOClass" = "AGXAcceleratorG14X"
      "model" = "Apple M3 Pro"
      "gpu-core-count" = 18
      "PerformanceStatistics" = {"In use system memory (driver)"=0,"Alloc system memory"=3221225472,"Tiler Utilization %"=7,"Renderer Utilization %"=9,"Device Utilization %"=12,"In use system memory"=1073741824}
    }
"""

    def test_apple_gpu(self):
        a = gpu.parse_ioreg(self.OUT)[0]
        self.assertEqual((a["name"], a["cores"], a["dedicated"], a["load"]), ("Apple M3 Pro", 18, GiB, 12.0))
        self.assertTrue(a["unified"])
        self.assertEqual([e["label"] for e in a["engines"]], ["Renderer", "Tiler"])
        self.assertEqual(a["state"]["title"], "Uses the RAM")
        self.assertEqual([t["key"] for t in a["tiles"]], ["gpu-used", "gpu-load"])

    def test_nothing_readable(self):
        self.assertEqual(gpu.parse_ioreg(""), [])
        self.assertEqual(gpu.parse_ioreg("+-o Something  <class X>\n    {\n    }\n"), [])


if __name__ == "__main__":
    unittest.main()
