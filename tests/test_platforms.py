"""The macOS parsers and the Windows naming, grouping, segments and pressure. These are plain functions, so they
run on any system. Run: python -m unittest"""
import unittest

from ramhealth import mac, windows

GiB = 1024 ** 3
MiB = 1024 ** 2


class MacParseTest(unittest.TestCase):
    TOP = """Processes: 612 total, 3 running, 609 sleeping, 3201 threads
PhysMem: 31G used (3068M wired, 16G compressor), 88M unused.

PID    MEM
1234   16G
88     1.2G+
4      512M-
77     900K
"""

    def test_top_processes(self):
        procs = mac.parse_top(self.TOP)
        self.assertEqual([p["pid"] for p in procs], [1234, 88, 4, 77])
        self.assertEqual(procs[0]["mem"], 16 * GiB)
        self.assertEqual(procs[2]["mem"], 512 * MiB)

    def test_physmem(self):
        m = mac.parse_physmem(self.TOP)
        self.assertEqual((m["used"], m["wired"], m["compressor"], m["unused"]),
                         (31 * GiB, 3068 * MiB, 16 * GiB, 88 * MiB))

    def test_swap(self):
        used, total = mac.parse_swap("total = 10240.00M  used = 9439.88M  free = 800.12M  (encrypted)")
        self.assertEqual(total, 10240 * MiB)
        self.assertAlmostEqual(used / MiB, 9439.88, places=1)

    def test_vm_stat(self):
        out = """Mach Virtual Memory Statistics: (page size of 16384 bytes)
Pages free:                               1000.
Pages speculative:                         500.
Anonymous pages:                        100000.
Pages wired down:                        20000.
Pages occupied by compressor:            30000.
Pages stored in compressor:              90000.
File-backed pages:                       40000.
Swapins:                                  3000.
Swapouts:                                 7000.
"""
        vm = mac.parse_vm_stat(out)
        page = 16384
        self.assertEqual(vm["free"], 1500 * page)
        self.assertEqual(vm["anonymous"], 100000 * page)
        self.assertEqual(vm["compressed_original"], 90000 * page)
        self.assertEqual(vm["swapouts"], 7000 * page)
        self.assertEqual(vm["swapins"], 3000 * page)

    def test_segments_add_up_to_the_ram(self):
        vm = {"anonymous": 10 * GiB, "compressor_ram": 2 * GiB, "wired": 3 * GiB, "file_cache": 6 * GiB,
              "free": GiB}
        segs = mac.segments(32 * GiB, vm)
        self.assertEqual(sum(s["bytes"] for s in segs), 32 * GiB)
        self.assertEqual(next(s for s in segs if s["key"] == "kernel")["bytes"], 13 * GiB)

    def test_vmmap(self):
        out = "TOTAL                              5.2G   1.1G   812.4M   210.5M   0K   0K   0K   1000\n"
        in_ram, out_ = mac.parse_vmmap(out)
        self.assertAlmostEqual(in_ram / MiB, 812.4, places=0)
        self.assertAlmostEqual(out_ / MiB, 210.5, places=0)
        self.assertIsNone(mac.parse_vmmap("vmmap: no process"))

    def test_app_names(self):
        self.assertEqual(mac.app_name("/Applications/Google Chrome.app/Contents/Frameworks/Helper.app/Contents/MacOS/x", ""),
                         "Google Chrome")
        self.assertEqual(mac.app_name("/usr/bin/java", "org.gradle.launcher.daemon.bootstrap.GradleDaemon"),
                         "Gradle daemon")
        self.assertEqual(mac.app_name("/usr/libexec/" + mac.VZ_PROCESS, ""), "Virtual machines")
        self.assertEqual(mac.app_name("/usr/sbin/mDNSResponder", ""), "mDNSResponder")

    def test_pressure(self):
        self.assertEqual(mac.pressure_level("4")["level"], "critical")
        self.assertEqual(mac.pressure_level("")["level"], "unknown")


class WindowsNameTest(unittest.TestCase):
    def test_known_programs(self):
        self.assertEqual(windows.friendly_name("svchost.exe"), "Windows services (svchost)")
        self.assertEqual(windows.friendly_name("MsMpEng.exe"), "Microsoft Defender")
        self.assertEqual(windows.friendly_name("vmmemWSL"), "WSL (Linux virtual machine)")

    def test_product_name(self):
        self.assertEqual(windows.friendly_name("chrome.exe", "Google Chrome", "Google Chrome"), "Google Chrome")
        self.assertEqual(windows.friendly_name("Code.exe", "Visual Studio Code", "Visual Studio Code"),
                         "Visual Studio Code")

    def test_windows_parts_go_by_description(self):
        self.assertEqual(windows.friendly_name("explorer.exe", "Microsoft® Windows® Operating System",
                                               "Windows Explorer"), "Windows Explorer")

    def test_marks_and_versions_are_dropped(self):
        self.assertEqual(windows.clean_product("Acrobat Collaboration Synchronizer 26.3"),
                         "Acrobat Collaboration Synchronizer")
        self.assertEqual(windows.clean_product("Foo(R) Bar™  v1.2.3"), "Foo Bar")

    def test_falls_back_to_the_program_name(self):
        self.assertEqual(windows.friendly_name("xi_map.exe"), "xi_map")
        self.assertEqual(windows.friendly_name("tool.EXE", "", ""), "tool")


class WindowsGroupTest(unittest.TestCase):
    def p(self, pid, ppid, name, app):
        return {"pid": pid, "ppid": ppid, "name": name, "app": app}

    def test_webview_belongs_to_the_app_that_opened_it(self):
        procs = [self.p(10, 1, "ms-teams.exe", "Microsoft Teams"),
                 self.p(11, 10, "msedgewebview2.exe", "Microsoft Edge WebView2"),
                 self.p(12, 11, "msedgewebview2.exe", "Microsoft Edge WebView2")]
        windows.assign_apps(procs)
        self.assertEqual([p["app"] for p in procs], ["Microsoft Teams"] * 3)

    def test_webview_of_a_shared_host_keeps_its_name(self):
        procs = [self.p(5, 1, "explorer.exe", "Windows Explorer"),
                 self.p(11, 5, "msedgewebview2.exe", "Microsoft Edge WebView2")]
        windows.assign_apps(procs)
        self.assertEqual(procs[1]["app"], "Microsoft Edge WebView2")

    def test_a_parent_loop_ends(self):
        procs = [self.p(11, 12, "msedgewebview2.exe", "W"), self.p(12, 11, "msedgewebview2.exe", "W")]
        windows.assign_apps(procs)
        self.assertEqual(procs[0]["app"], "W")


class WindowsMemoryTest(unittest.TestCase):
    COUNTERS = {"free": GiB, "standby": 6 * GiB, "modified": GiB, "pool_nonpaged": GiB, "pool_paged": GiB,
                "driver": 0, "code": 0}

    def test_segments_add_up_to_the_ram(self):
        segs = windows.segments(32 * GiB, self.COUNTERS, apps=16 * GiB, compressed=2 * GiB)
        self.assertEqual(sum(s["bytes"] for s in segs), 32 * GiB)
        by = {s["key"]: s["bytes"] for s in segs}
        self.assertEqual(by["shared"], 24 * GiB - 16 * GiB - 2 * GiB - 2 * GiB)

    def test_segments_never_pass_in_use(self):
        segs = windows.segments(16 * GiB, self.COUNTERS, apps=20 * GiB, compressed=2 * GiB)
        by = {s["key"]: s["bytes"] for s in segs}
        self.assertEqual(sum(s["bytes"] for s in segs), 16 * GiB)
        self.assertEqual((by["apps"], by["compressed"], by["kernel"], by["shared"]), (8 * GiB, 0, 0, 0))

    def test_pressure(self):
        self.assertEqual(windows.pressure_level(10 * GiB, 32 * GiB, 20 * GiB, 64 * GiB)["level"], "normal")
        self.assertEqual(windows.pressure_level(2 * GiB, 32 * GiB, 20 * GiB, 64 * GiB)["why"], "available")
        p = windows.pressure_level(10 * GiB, 32 * GiB, 56 * GiB, 64 * GiB)
        self.assertEqual((p["level"], p["why"]), ("warning", "commit"))
        self.assertIn("88% of the 64.0 GB limit", p["detail"])
        self.assertEqual(windows.pressure_level(10 * GiB, 32 * GiB, 62 * GiB, 64 * GiB)["level"], "critical")
        self.assertEqual(windows.pressure_level(GiB, 32 * GiB, 20 * GiB, 64 * GiB)["level"], "critical")

    def test_os_name(self):
        self.assertEqual(windows.os_name("Windows 10 Pro", "25H2", "26200"), "Windows 11 Pro 25H2")
        self.assertEqual(windows.os_name("Windows 10 Home", "22H2", "19045"), "Windows 10 Home 22H2")


if __name__ == "__main__":
    unittest.main()
