"""The shared exposure is confirmed per camera: one that missed a push gets it again (no hardware)."""
from podcontrol import sharedae


class Pod:
    def __init__(self, replies):
        self.replies, self.sent = replies, []

    def manual_all(self, timeout=5.0, **kw):
        self.sent.append(kw)
        return dict(self.replies)


def _ae(replies):
    ae = sharedae.SharedAE(Pod(replies))
    ae.wb_base = None
    ae.last = {"exp_us": 1000, "analog_x": 2.0, "boost_x": 1.0625}
    ae.li = ae._applied_li = 0.0
    return ae


def _poll(ae, **online):
    exp, analog, _ = ae._li_to_exp_gain(ae._applied_li)
    return {sid: {"online": on, "optype": "MANUAL", "exp_us": exp, "again_x": analog} for sid, on in online.items()}


OK = "OK manual again=2048 dgain=1024 ispdgain=1088 exptime=1000"


def test_all_confirmed_needs_no_repeat():
    ae = _ae({"A": OK, "B": "NOTE sensor DGain is pinned\n" + OK})
    ae.apply()
    assert ae.exp_unconfirmed == []
    assert not ae.repin_needed(_poll(ae, A=True, B=True))


def test_missed_camera_is_pushed_again_once_it_answers():
    ae = _ae({"A": OK, "B": None})
    ae.apply()
    assert ae.exp_unconfirmed == ["B"]
    assert not ae.repin_needed(_poll(ae, A=True, B=False))      # still away: wait
    assert ae.repin_needed(_poll(ae, A=True, B=True))           # back: push again
    ae.pod.replies["B"] = OK
    ae.apply()
    assert ae.exp_unconfirmed == [] and len(ae.pod.sent) == 2
    assert not ae.repin_needed(_poll(ae, A=True, B=True))


def test_refusal_counts_on_both_platforms_and_when_latched():
    ae = _ae({"A": "ERROR SetExposureAttr 0xa01c8003",
              "B": "  manual set: again=2048 ispdg=1088 dgain=1024 exp=1000 us : ERROR set failed"})
    ae.apply()
    assert ae.exp_unconfirmed == ["A", "B"]
    ae.latched = True
    assert ae.repin_needed(_poll(ae, A=True, B=True))


def test_dry_run_pod_reply_is_not_a_refusal():
    ae = _ae({})
    ae.apply()
    assert ae.exp_unconfirmed == []
