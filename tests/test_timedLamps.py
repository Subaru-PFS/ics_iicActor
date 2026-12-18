"""The lamp commands a timed-lamp sequence sends, for the lamps that are lit once for the whole run."""
import types

import pytest

import ics.iicActor.utils.translate as translate
from ics.iicActor.sps.expose import SpsExpose
from ics.iicActor.sps.timedLamps import TimedLampsSequence
from ics.utils.sps.exposureTiming import ExposureTiming

EXPOSURE_CONFIG = dict(ramp=dict(nReadMin=3, nExtraReadPerIrp={4: 4}, irpRatio=4, finalReadAtCcdRows={4: 0.8}),
                       timing=dict(h4StartupTime=8, ccdWipeTime=5, shutterTransientTime=1, ccdReadTime=41,
                                   exposureMargin=5))
READ_TIME = 10.86
IRP_RATIO = 4


@pytest.fixture(autouse=True)
def exposureTiming(monkeypatch):
    """The sps.yaml exposure section, fixed."""
    monkeypatch.setattr(ExposureTiming, 'fromInstdata', classmethod(lambda cls: cls(EXPOSURE_CONFIG)))


@pytest.fixture(autouse=True)
def specify(monkeypatch):
    """SpsExpose.specify, recording its arguments instead of building an exposure."""
    monkeypatch.setattr(SpsExpose, 'specify',
                        classmethod(lambda cls, sequence, exptype, exptime, cams, **kwargs:
                                    ('expose', exptime, kwargs)))


class CmdKeys(dict):
    """Parsed command keywords, as opscore hands them over: name -> object with `values`."""

    def __init__(self, **keywords):
        super().__init__({name: types.SimpleNamespace(values=[value]) for name, value in keywords.items()})


class Sequence(list):
    """What TimedLampsSequence.expose reaches: add, checkReady, lightSource and doTest."""

    doTest = False
    lightSource = types.SimpleNamespace(lampsActor='pfilamps')

    def add(self, actor, cmdStr, **kwargs):
        list.append(self, (actor, cmdStr))

    def checkReady(self, spsExpose, cams):
        pass


def cams(*names):
    return [types.SimpleNamespace(name=name, arm=name[0]) for name in names]


def expose(duplicate=1, **lamps):
    """The steps of a timed-lamp arc with `lamps` on b1 and r1."""
    lampKeys = translate.lampsKeys(CmdKeys(**lamps))
    lampKeys.update(h4ReadTime=READ_TIME, h4IrpRatio=IRP_RATIO)
    sequence = Sequence()
    TimedLampsSequence.expose(sequence, 'arc', lampKeys, cams('b1', 'r1'), duplicate=duplicate)
    return sequence


def total(lampTime, duplicate=1):
    return TimedLampsSequence.computeLampTotalSecs(lampTime, arms={'b', 'r'}, duplicate=duplicate,
                                                   h4ReadSecs=READ_TIME, h4IrpRatio=IRP_RATIO)


def prepares(sequence, actor):
    """The lamp times of each prepare sent to `actor`, in order, as sets of `lamp=secs`."""
    return [set(cmdStr.split()[1:]) for step in sequence if step[0] == actor
            for cmdStr in [step[1]] if cmdStr.startswith('prepare')]


def test_hgcdAloneIsUnchanged():
    sequence = expose(hgcd=15)

    assert prepares(sequence, 'lamps') == [{f'hgcd={total(15)}'}]
    assert sequence[1:3] == [('lamps', 'waitForReadySignal'), ('lamps', 'go noWait')]
    [(_, exptime, kwargs)] = [step for step in sequence if step[0] == 'expose']
    assert exptime == 15 and kwargs['doLamps'] is False and kwargs['bckIlluminators'] == ['pfilamps']


def test_kryptonIsLitWithHgcd():
    sequence = expose(hgcd=15, krypton=10, argon=0, neon=0, xenon=0)

    assert prepares(sequence, 'lamps') == [{f'hgcd={total(15)}', f'krypton={total(10)}'}]
    [(_, exptime, kwargs)] = [step for step in sequence if step[0] == 'expose']
    assert exptime == 15 and kwargs['doLamps'] is False


def test_longerLampIsCappedToHgcd():
    sequence = expose(hgcd=15, krypton=20)

    assert prepares(sequence, 'lamps') == [{f'hgcd={total(15)}', f'krypton={total(15)}'}]
    [(_, exptime, _)] = [step for step in sequence if step[0] == 'expose']
    assert exptime == 15


def test_duplicatesArePreparedOnce():
    sequence = expose(duplicate=3, hgcd=15, krypton=20)

    assert prepares(sequence, 'lamps') == [{f'hgcd={total(15, 3)}', f'krypton={total(15, 3)}'}]
    assert len([step for step in sequence if step[0] == 'expose']) == 3


def test_shorterLampRefusesDuplicates():
    with pytest.raises(ValueError, match='use duplicate=1'):
        expose(duplicate=3, hgcd=15, krypton=10)
    with pytest.raises(ValueError, match='use duplicate=1'):
        expose(duplicate=2, iisHgar=15, iisKrypton=10)


def test_zeroLampStaysOffWithShutterTiming():
    sequence = expose(hgcd=15, argon=0, doShutterTiming=True)

    assert prepares(sequence, 'lamps') == [{f'hgcd={total(20)}'}]


def test_zeroLampIsNotTimed():
    lampKeys = translate.lampsKeys(CmdKeys(krypton=20, argon=0, doShutterTiming=True))

    assert lampKeys['argon'] == 0 and lampKeys['krypton'] == 25 and lampKeys['shutterTiming'] == 20


def test_iisLampIsLitWithIisHgar():
    sequence = expose(iisHgar=15, iisKrypton=20)

    assert prepares(sequence, 'iis') == [{f'hgar={total(15)}', f'krypton={total(15)}'}]


def test_otherLampsArePreparedPerExposure():
    sequence = expose(duplicate=2, krypton=20)

    assert prepares(sequence, 'lamps') == [{'krypton=20'}, {'krypton=20'}]


def test_capFollowsShutterTiming():
    lampKeys = translate.lampsKeys(CmdKeys(hgcd=15, krypton=20, doShutterTiming=True))

    assert lampKeys['krypton'] == 20 and lampKeys['hgcd'] == 20 and lampKeys['shutterTiming'] == 15


def test_noCapWithoutSlowLamp():
    lampKeys = translate.lampsKeys(CmdKeys(krypton=20, argon=10, hgcd=0))

    assert lampKeys['krypton'] == 20 and lampKeys['argon'] == 10 and lampKeys['hgcd'] == 0
