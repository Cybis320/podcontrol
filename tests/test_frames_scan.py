"""scan_station follows RMS's own FramesFiles directories and nothing else."""
import os
import time

from podcontrol import frames
from podcontrol.stations import Station


def _frame(root, sid, t, sub=None):
    g = time.gmtime(t)
    day = time.strftime("%Y%m%d", g) + "-%03d" % g.tm_yday
    d = sub or os.path.join(root, time.strftime("%Y", g), day, day + "_" + time.strftime("%H", g))
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, "%s_%s_%s_%03d_n.jpg" % (sid, time.strftime("%Y%m%d", g), time.strftime("%H%M%S", g), 0))
    open(p, "wb").close()
    return p


def _scan(tmp_path, strays):
    sid = "XX0001"
    root = os.path.join(str(tmp_path), "FramesFiles")
    now = int(time.time())
    live = _frame(root, sid, now - 20)
    assert frames.frame_capture_time(live) is not None      # the helper writes names RMS-style
    year, day = os.path.dirname(os.path.dirname(os.path.dirname(live))), os.path.dirname(os.path.dirname(live))
    for level, name in strays:
        base = {"root": root, "year": year, "day": day}[level]
        _frame(root, sid, now - 7 * 86400, sub=os.path.join(base, name))
    frames._DIR_CACHE.clear()
    found = frames.scan_station(Station(sid, "192.0.2.1", str(tmp_path)))
    return live, found


def test_plain_tree(tmp_path):
    live, found = _scan(tmp_path, [])
    assert found and found[0][1] == live


def test_expanded_archive_beside_the_year(tmp_path):
    # what happened on USL00K: a directory that sorts after "2026"
    live, found = _scan(tmp_path, [("root", "XX0001_20261130-010355_to_20261130-132934_frames_timelapse")])
    assert found and found[0][1] == live


def test_stray_directories_at_every_level(tmp_path):
    live, found = _scan(tmp_path, [("root", "zz_old"), ("year", "zz_extracted"), ("year", "99999999-999 copy"),
                                   ("day", "zz_extracted"), ("day", "unpacked")])
    assert found and found[0][1] == live
    assert all(os.path.dirname(p) == os.path.dirname(live) for _, p in found)
