"""Night gain calibration against a simulated camera on a dark sky (no hardware).

The camera clips its picture at zero before measuring, as the real one does, so a sky near
black reads with less noise than it has.
"""
import math
import re
import types

import pytest

from podcontrol import nightcal as nc

EXCESS = {22924: 0.0, 16384: 0.3, 11585: 1.5, 8192: 2.0, 5793: 2.5, 4096: 3.2}   # e- the camera adds per gain


def _censored(mu, sd):
    """Mean and standard deviation of a normal (mu, sd) clipped at zero."""
    a = mu/sd
    cdf, pdf = 0.5*(1 + math.erf(a/math.sqrt(2))), math.exp(-a*a/2)/math.sqrt(2*math.pi)
    m = mu*cdf + sd*pdf
    return m, math.sqrt(max((mu*mu + sd*sd)*cdf + mu*sd*pdf - m*m, 1e-12))


class Cam:
    """One camera: `sky` electrons per pixel per frame, `resp22` linear units of sky at 22.39x."""

    def __init__(self, sky=1.6, resp22=7.0, offset=3.7, black=236, takes_black=True, follows_black=True):
        self.sky, self.resp22, self.offset = sky, resp22, offset
        self.black0 = self.black = black
        self.takes_black, self.follows_black = takes_black, follows_black
        self.again, self.ispd, self.exp, self.exp_night = 16384, 1088, 39941, 39941
        self.log = []

    def send(self, cmd):
        self.log.append(cmd)
        if cmd == "sysinfo":
            return "sysinfo soc=gk7205v200"
        if cmd == "blacklevel":
            return ("blacklevel OpType=MANUAL levels=[%d,%d,%d,%d]" % ((self.black,)*4)) if self.takes_black else "ERROR"
        m = re.match(r"blacklevel (\d+)", cmd)
        if m:
            self.black = int(m.group(1))
            return "ok"
        m = re.match(r"manual -a (\d+) -i (\d+|restore) -e (\d+)", cmd)
        if m:
            self.again, self.exp = int(m.group(1)), int(m.group(3))
            self.ispd = 1088 if m.group(2) == "restore" else int(m.group(2))
            return "ok"
        if cmd.startswith("noise_stats"):
            g = self.again/22924.0
            resp, e = self.resp22*g, self.exp/float(self.exp_night)
            sd = resp/self.sky*math.sqrt(self.sky*e + EXCESS[self.again]**2)       # shot noise + the camera's own
            lift = (self.black0 - self.black)*self.ispd/1024.0 if self.follows_black else 0.0
            m_, s_ = _censored(self.offset + resp*e + lift, sd)
            return ("noise_stats frames=25 step=8 samples=24990 region=120,67,1800,1013 mean_lin=%.3f std_lin=%.4f "
                    "snr=1 mean_code=9 max_code=40 clip_pct=0.0000 again=%d ispdgain=%d exp_us=%d decode=table "
                    "lin_per_code=%.3f elapsed_ms=1400" % (m_, s_, self.again, self.ispd, self.exp, nc.code_step(m_)))
        return "ok"


@pytest.fixture
def pod(monkeypatch, tmp_path):
    cams = {}
    clock = [1.8e9]

    def send(ip, cmd, timeout=5.0):
        clock[0] += 0.3
        return cams[ip].send(cmd)

    monkeypatch.setattr(nc, "send", send)
    monkeypatch.setattr(nc, "send_live", send)
    monkeypatch.setattr(nc.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + s))
    monkeypatch.setattr(nc.time, "time", lambda: clock[0])
    monkeypatch.setattr(nc, "RUN_DIR", str(tmp_path))

    def make(**kinds):
        stations = []
        for i, (sid, cam) in enumerate(sorted(kinds.items())):
            ip = "10.0.0.%d" % (i + 1)
            cams[ip] = cam
            stations.append(types.SimpleNamespace(id=sid, ip=ip, settings_path=None,
                                                  mode_cmd=lambda mode: "manual -a 16384 -i 1088 -e 39941"))
        return types.SimpleNamespace(stations=stations)
    return make


def test_a_dark_sky_at_the_production_black_gives_no_proposal(pod):
    # The camera does not take `blacklevel`: every step from 8x up sits within 2.5 sigma of black
    a = Cam(takes_black=False)
    res = nc.calibrate_pod(pod(A=a, B=Cam(sky=1.0, resp22=5.5, takes_black=False)), force=True)

    assert res["pod_again"] is None and res.get("pod_ispd") is None
    for c in res["cameras"].values():
        assert not c["ok"] and c["reason"].startswith("sky too close to black to measure")
        assert c.get("chosen") is None
    assert "none (no camera whose gains could be compared" in nc.format_table(res)


def test_the_sweep_lowers_the_black_and_compares_the_top_gains(pod):
    a, b = Cam(), Cam(sky=1.0, resp22=5.5)
    res = nc.calibrate_pod(pod(A=a, B=b), force=True)

    for cam, c in zip((a, b), (res["cameras"]["A"], res["cameras"]["B"])):
        assert c["ok"], c["reason"]
        assert 0 < c["lift_counts"] <= nc.LIFT_MAX
        assert cam.black == cam.black0                       # put back as found
        top = {r["again_set"]: r for r in c["rows"]}
        assert top[22924]["eligible"] and top[16384]["eligible"]
        # the noise read at the lowered black is the camera's own, not the clipped one
        true = cam.resp22*math.sqrt(cam.sky)/cam.sky
        assert top[22924]["std_lin"] == pytest.approx(true, rel=0.01)
        # what is shown and recommended is the production level
        assert top[22924]["mean_lin_raw"] == pytest.approx(cam.offset + cam.resp22, abs=0.3)
        assert c["sky_e"] == pytest.approx(cam.sky, rel=0.1)
    # 16x adds 0.3 e- and the 1 e- sky allows 0.2: the pod needs the top gain
    assert res["pod_again"] == 22924
    assert "black lowered" in nc.format_table(res)


def test_a_camera_that_does_not_follow_the_black_is_measured_as_found(pod):
    a = Cam(follows_black=False)
    res = nc.calibrate_pod(pod(A=a), force=True)
    assert a.black == a.black0 and not res["cameras"]["A"].get("lift_counts")
    assert not res["cameras"]["A"]["ok"] and res["pod_again"] is None


def test_a_sky_clear_of_black_is_left_alone(pod):
    a = Cam(sky=30.0, resp22=130.0)
    res = nc.calibrate_pod(pod(A=a), force=True)
    assert not any(c.startswith("blacklevel ") for c in a.log)
    assert res["cameras"]["A"]["ok"] and res["cameras"]["A"]["lift_counts"] == 0


def test_measurable_needs_two_steps_and_a_top_gain():
    rows = lambda ok: [{"again_set": g, "eligible": g in ok, "why": "" if g in ok else "black clip (sky 1.9 sigma)"}
                       for g in nc.STEPS]
    assert nc.measurable(rows({22924, 16384, 11585})) == (True, "")
    assert nc.measurable(rows({16384, 4096}))[0]
    for ok in ({5793}, {5793, 4096}, set()):                 # the 2026-12-07 run: USL00L/M, USL00P/Q, USL00K
        good, why = nc.measurable(rows(ok))
        assert not good and why.startswith("sky too close to black to measure")


def test_another_swept_gain_can_be_applied_in_place_of_the_proposal(pod, monkeypatch, tmp_path):
    a, b = Cam(), Cam(sky=1.0, resp22=5.5)
    p = pod(A=a, B=b)
    res = nc.calibrate_pod(p, force=True)
    monkeypatch.setattr(nc, "LOG", str(tmp_path/"nightcal.jsonl"))
    assert res["pod_again"] == 22924

    # what the pick costs, from the run's own table
    assert nc.gain_cost(res, 22924).startswith("22.39x: +0% noise")
    assert "8.00x: +" in nc.gain_cost(res, 8192) and "worst camera, B" in nc.gain_cost(res, 8192)
    assert "not measured in this run (quantized" in nc.gain_cost(res, 4096)

    with pytest.raises(RuntimeError):
        nc.apply(p, res, again=12000)                        # not a swept step

    notes = nc.apply(p, res, again=8192)
    assert notes[0].startswith("OVERRIDE of the proposal (22.39x): 8.00x: +")
    assert a.again == b.again == 8192
    import json
    rec = json.loads(open(nc.LOG).read().splitlines()[-1])
    assert rec["applied_again"] == 8192 and rec["override"]["proposed_again"] == 22924
    assert rec["applied_ispd"] == nc.ispd_for(res, 8192)

    # the proposal itself is not an override
    nc.apply(p, res)
    rec = json.loads(open(nc.LOG).read().splitlines()[-1])
    assert rec["applied_again"] == 22924 and rec["override"] is None


def test_a_gain_can_be_set_by_hand_when_nothing_is_proposed(pod, monkeypatch, tmp_path):
    a = Cam(takes_black=False)
    p = pod(A=a)
    res = nc.calibrate_pod(p, force=True)
    monkeypatch.setattr(nc, "LOG", str(tmp_path/"nightcal.jsonl"))
    assert res["pod_again"] is None
    with pytest.raises(RuntimeError):
        nc.apply(p, res)
    assert "not measured in this run" in nc.gain_cost(res, 16384)
    notes = nc.apply(p, res, again=16384)
    assert notes[0].startswith("OVERRIDE of the proposal (none)") and a.again == 16384
