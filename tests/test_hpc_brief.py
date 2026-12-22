import importlib.util
import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from test_hpc_ui import job  # noqa: E402

spec = importlib.util.spec_from_file_location(
    "hpc_brief", os.path.join(HERE, "..", "scripts", "hpc-brief.py"))
hb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hb)

REPLY = "\n".join([
    "@@me", "me", "@@jobs",
    job(limit="2:00:00", elapsed="1:00:00", name="fit"),
    job(id="9", name="next", state="PENDING"),
    job(id="7", user="big", cpus="90"), "@@tres", "@@parts",
    "normal*|up|1-00:00:00", "@@nodes",
    "NodeName=c1 State=MIXED CPUAlloc=94 CPUTot=100 RealMemory=2048 "
    "AllocMem=0 Partitions=normal AllocTRES=",
    "NodeName=c2 State=DOWN CPUAlloc=0 CPUTot=100 RealMemory=2048 "
    "AllocMem=0 Partitions=normal AllocTRES=",
    "@@about", "slurm 25", "mycluster", "@@past", "1|a|COMPLETED",
    "2|b|TIMEOUT", "3|b|TIMEOUT", "4|c|CANCELLED by 5",
    "@@starts", "9|2026-12-22T13:12:44", "@@quota",
    " /home 97618M 400G 440G 385k 0 0", "@@end", ""])


class Brief(unittest.TestCase):
    def test_summary(self):
        text = "\n".join(hb.brief("h", hb.facts(REPLY), 60, False))
        for want in ["2 nodes, 100 CPUs", "94%", "1 node out of service",
                     "6 CPUs, up to 6 on one node", "1 running (4 CPUs)",
                     "fit in 59 min", "next about 12-22 13:12",
                     "1 done, 2 failed: b (timeout) ×2",
                     "big holds 96%", "95 of 400 GB"]:
            self.assertIn(want, text)

    def test_line(self):
        self.assertEqual(hb.line("h", hb.facts(REPLY)), "mycluster 47% ●1 ○1 ✗2")


class Cache(unittest.TestCase):
    def test_a_cluster_is_not_asked_again_too_soon(self):
        for reply in ((REPLY, ""), ("", "down")):
            with tempfile.TemporaryDirectory() as d, \
                    mock.patch.object(hb, "CACHE", d), \
                    mock.patch.object(hb, "ask", return_value=reply) as ask:
                for _ in range(3):
                    hb.update("h", 600)
                self.assertEqual(ask.call_count, 1)

    def test_a_failure_keeps_the_last_reply(self):
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(hb, "CACHE", d), \
                mock.patch.object(hb, "ask", side_effect=[
                    (REPLY, ""), ("", "down")]):
            hb.update("h", 0)
            c = hb.update("h", 0)
            self.assertEqual((c["text"], c["error"]), (REPLY, "down"))


if __name__ == "__main__":
    unittest.main()
