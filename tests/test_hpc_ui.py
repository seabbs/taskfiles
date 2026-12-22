"""Run with: python3 -m unittest discover tests"""
import importlib.util
import os
import unittest

PATH = os.path.join(os.path.dirname(__file__), "..", "scripts", "hpc-ui.py")
spec = importlib.util.spec_from_file_location("hpc_ui", PATH)
ui = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ui)


def job(**kw):
    d = dict.fromkeys(ui.JOB_FIELDS, "")
    d.update(id="1", name="a", state="RUNNING", user="me", cpus="4",
             partition="normal", elapsed="1:00", limit="10:00", gres="N/A")
    d.update(kw)
    return ui.SEP.join(d[f] for f in ui.JOB_FIELDS)


def snapshot(*jobs, tres=()):
    return ui.Snapshot("\n".join(
        ["@@me", "me", "@@jobs", *jobs, "@@tres", *tres, "@@parts", "normal*|up|1-00:00:00",
         "gpu|up|infinite", "@@nodes",
         "NodeName=c1 State=MIXED CPUAlloc=4 CPUTot=8 RealMemory=2048 "
         "AllocMem=1024 Gres=(null) Partitions=normal AllocTRES=cpu=4",
         "NodeName=g1 State=IDLE CPUAlloc=0 CPUTot=8 RealMemory=2048 "
         "AllocMem=0 Gres=gpu:a100:4(S:0-1) Partitions=gpu "
         "AllocTRES=cpu=1,gres/gpu=2,gres/gpu:a100=2", "@@end", ""]))


class Parsing(unittest.TestCase):
    def test_seconds(self):
        for text, want in [("1-02:03:04", 93784), ("2:03:04", 7384),
                           ("3:04", 184), ("5", 300), ("UNLIMITED", None),
                           ("1-00:00:00", 86400), ("", None)]:
            self.assertEqual(ui.seconds(text), want, text)

    def test_gpu_count(self):
        for text, want in [("N/A", 0), ("gres/gpu:2", 2), ("gres:gpu", 1),
                           ("gpu:a100:4(S:0-1)", 4), (None, 0),
                           ("cpu=1,gres/gpu=2,gres/gpu:a100=2", 2)]:
            self.assertEqual(ui.gpu_count(text), want, text)

    def test_expand_nodes(self):
        self.assertEqual(ui.expand_nodes("c[01-03,7],g1"),
                         ["c01", "c02", "c03", "c7", "g1"])
        self.assertEqual(ui.expand_nodes(""), [])

    def test_ansi(self):
        self.assertEqual(ui.parse_ansi("\x1b[1;31mhi\x1b[0m x\x1b[2K"),
                         [("hi", (1, True, False)), (" x", ui.PLAIN)])
        self.assertEqual(ui.parse_ansi("10%\r20%\r"), [("20%", ui.PLAIN)])
        self.assertEqual(ui.parse_ansi("\x1b[38;5;9mz"), [("z", ui.PLAIN)])

    def test_fit(self):
        self.assertEqual(ui.fit("abcdef", 4), "abc…")
        self.assertEqual(ui.fit("ab", 4, True), "  ab")
        self.assertEqual(ui.width(ui.fit("日本語", 4)), 4)


class Cancelling(unittest.TestCase):
    def test_ids(self):
        self.assertIn("scancel 12 ", ui.cancel_command("12"))
        self.assertIn("scancel 12_3 ", ui.cancel_command("12_3"))
        self.assertIn("scancel -t PENDING 12 ",
                      ui.cancel_command("12_[4-9%2]"))
        self.assertIsNone(ui.cancel_command("12; rm -rf ~"))


class Snap(unittest.TestCase):
    def test_kinds_and_totals(self):
        s = snapshot(job(), job(id="2", partition="gpu", gres="gres/gpu:2"),
                     job(id="3", user="b", state="PENDING", cpus="8"))
        self.assertEqual([j.kind for j in s.jobs], ["CPU", "GPU", "CPU"])
        parts = {p.name: p for p in s.parts}
        self.assertEqual(parts["gpu"].gpus_used, 2)
        self.assertEqual(parts["gpu"].gpus, 4)
        self.assertEqual(parts["normal"].pending, 1)
        users = {u.name: u for u in s.users}
        self.assertEqual((users["me"].run_cpu, users["me"].run_gpu), (4, 2))
        self.assertEqual(users["b"].wait_cpu, 8)

    def test_gpus_come_from_the_allocation(self):
        s = snapshot(job(partition="gpu"), tres=[
            "1      cpu=8,mem=73G,gres/gpu=2,gres/gpu:a100=2   "])
        self.assertEqual(s.jobs[0].ngpu, 2)

    def test_control_characters_are_dropped(self):
        self.assertEqual(snapshot(job(name="a\x1b[2Jb")).jobs[0].name,
                         "a[2Jb")

    def test_cut_off_reply_is_an_error(self):
        with self.assertRaises(ValueError):
            ui.Snapshot("@@me\nme\n@@jobs\n")


class Layout(unittest.TestCase):
    def test_columns_fit(self):
        for cls in (ui.Jobs, ui.Users, ui.Parts, ui.Nodes, ui.History):
            for total in (40, 80, 120, 200):
                plan = ui.layout(cls.columns, total)
                self.assertLessEqual(sum(w + 1 for _, w in plan), total)


if __name__ == "__main__":
    unittest.main()
