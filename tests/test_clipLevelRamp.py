"""iic measureClipLevel: MCS frames at levels of the fiducial LEDs and the bia ramped up together, the frames
handed to mcs measureClipLevel, and the LED and bia settings restored."""
import itertools
import types

import pytest

import ics.iicActor.Commands.FpsCmd as fpsCmdModule
import ics.iicActor.sequenceList.fps as fpsSequenceList
from ics.iicActor.utils.subcmd import CmdRet

RAMP = dict(exptime=0.8, nExposures=2, ledDutyCycle=[1, 3, 6, 10], biaPower=[10, 25, 50, 100])
ILLUMINATORS = dict(doTurnOnIlluminator=True, cableBLampOn=False, useMcsBiaControl=True)
CONFIG = dict(measureClipLevel=RAMP, illuminators=ILLUMINATORS)


class CmdKeys(dict):
    """Parsed command keywords, as opscore hands them over: name -> object with `values`."""

    def __init__(self, **keywords):
        super().__init__({name: types.SimpleNamespace(values=values) for name, values in keywords.items()})


def ramp(cmdKeys=None, **config):
    actor = types.SimpleNamespace(actorConfig=dict(CONFIG, measureClipLevel=dict(RAMP, **config)))
    return fpsSequenceList.ClipLevelRamp.fromCmdKeys(actor, cmdKeys or CmdKeys(), ledRestore=(100, 6.5),
                                                     biaRestore={'enu_sm2': 40.0, 'enu_sm1': 60.0})


def withVisit(sequence, visitId=1234):
    """Give the sequence a visit allocating frames from visitId * 100."""
    frames = itertools.count(visitId * 100)
    sequence.visit = types.SimpleNamespace(visitId=visitId, nextFrameId=lambda: next(frames))
    return sequence


def test_rampCommands():
    """At each level the bia power and the LED duty cycle are set, the LEDs turned on, and the frames taken;
    mcs then measures every frame, in the order taken."""
    sequence = withVisit(ramp())
    commands = [subCmd.fullCmd for subCmd in sequence]
    expected = ['mcs biaControl on', 'peb led on']
    frameIds = iter(range(123400, 123408))
    for dutyCycle, power in zip(RAMP['ledDutyCycle'], RAMP['biaPower']):
        expected += [f'sps bia on power={power}', f'peb led config ledperiod=100 dutycycle={dutyCycle}',
                     'peb led on']
        expected += [f'mcs expose object exptime=0.8 noCentroid frameId={next(frameIds)}' for _ in range(2)]
    expected.append('mcs measureClipLevel nExposures=2 frameIds=' + ','.join(str(f) for f in range(123400, 123408)))
    assert commands == expected


def test_frameIdsBeforeTheVisit():
    """Without a visit no frame is allocated."""
    sequence = ramp()
    assert sequence[-1].fullCmd == 'mcs measureClipLevel nExposures=2 frameIds=' + ','.join(['-1'] * 8)


def test_illuminatorsAndRestore():
    """The usual illuminators; the tail turns the LEDs and the bia off, restores them, and turns the LEDs off
    again."""
    sequence = ramp()
    assert [subCmd.fullCmd for subCmd in sequence[:2]] == ['mcs biaControl on', 'peb led on']
    assert [subCmd.fullCmd for subCmd in sequence.tail] == [
        'peb led off', 'sps bia off', 'peb led config ledperiod=100 dutycycle=6.5', 'enu_sm1 bia power=60.0',
        'enu_sm2 bia power=40.0', 'peb led off', 'mcs biaControl off', 'peb led off']


def test_userHeadExposureIsNotMeasured():
    """An MCS exposure of the user's head is not one of the ramp's frames."""
    sequence = withVisit(ramp(CmdKeys(head=['mcs expose object exptime=1'])))
    assert [subCmd.fullCmd for subCmd in sequence.head] == ['mcs expose object exptime=1']
    assert sequence[-1].fullCmd.endswith('frameIds=' + ','.join(str(f) for f in range(123400, 123408)))


def test_seqtype():
    assert ramp().seqtype == 'measureClipLevel'


@pytest.mark.parametrize('config', [dict(ledDutyCycle=[1, 3], biaPower=[10]), dict(ledDutyCycle=[1], biaPower=[10]),
                                    dict(ledDutyCycle=[1, 3, 3], biaPower=[10, 20, 30]),
                                    dict(ledDutyCycle=[1, 3], biaPower=[20, 10]),
                                    dict(ledDutyCycle=[0, 3], biaPower=[10, 20]),
                                    dict(ledDutyCycle=[1, 3], biaPower=[10, 120]),
                                    dict(ledDutyCycle=[1, 60], biaPower=[10, 20]),
                                    dict(exptime=0), dict(nExposures=1)])
def test_rampRefused(config):
    """Levels that differ in number, are fewer than two, do not rise, or are out of range (LED duty cycle
    above MAX_LED_DUTY_CYCLE); no exposure time; fewer than two frames per level."""
    with pytest.raises(ValueError):
        ramp(**config)


def key(*values):
    return types.SimpleNamespace(values=list(values))


def test_settingsFromReplies():
    """The LED settings are those of mode A (on); the bia power is the configured duty out of 255."""
    period, dutyCycle = fpsSequenceList.ledSettings({'ledperiod': key('0', '100', '100000'),
                                                     'dutycycle': key('0.0', '6.5', '10.0')})
    assert period == 100 and int(dutyCycle * 10.23) == 66
    assert fpsSequenceList.biaPower({'biaconfig': key('0', '1000', '153', '100')}) == 60
    assert fpsSequenceList.biaPower({'biaconfig': key('0', '1000', '102', '100')}) == 40


def test_restoreRoundTrips():
    """peb reports the LED duty cycle to 0.1 % and the board floors: every duty cycle the board can hold is
    restored to one reported the same, at most a step below, and that one is restored to itself. The enu
    rounds the power to one of 255 steps: every bia power is restored to the same step."""
    def restore(steps):
        reported = f'{steps / 10.23:0.1f}'
        _, restored = fpsSequenceList.ledSettings({'ledperiod': key('0', '100', '0'),
                                                   'dutycycle': key('0', reported, '0')})
        return int(restored * 10.23), reported

    for steps in range(1, 1024):
        restored, reported = restore(steps)
        assert f'{restored / 10.23:0.1f}' == reported and steps - 1 <= restored <= steps, (steps, restored)
        assert restore(restored)[0] == restored
    for raw in range(1, 256):
        power = fpsSequenceList.biaPower({'biaconfig': key('0', '1000', str(raw), '100')})
        assert 0 < power <= 100 and round(255 * power / 100) == raw


class Cmd:
    """A user command recording its replies."""

    def __init__(self):
        self.cmd = types.SimpleNamespace(keywords=CmdKeys())
        self.replies = []

    def inform(self, text):
        self.replies.append(('i', text))

    def fail(self, text):
        self.replies.append(('f', text))


def fpsCmd(replies):
    """An FpsCmd whose actors answer the status commands from `replies` (None: the command fails); the
    sequence it runs is kept in `ran`."""
    ran = []
    fpsCmd = fpsCmdModule.FpsCmd.__new__(fpsCmdModule.FpsCmd)

    def call(actor, cmdStr, forUserCmd=None, timeLim=None):
        answer = replies.get(f'{actor} {cmdStr}')
        reply = types.SimpleNamespace(keywords=[] if answer is None else
                                      [types.SimpleNamespace(name=name, values=values) for name, values in answer])
        return types.SimpleNamespace(didFail=answer is None, replyList=[reply])

    fpsCmd.actor = types.SimpleNamespace(actorConfig=CONFIG, cmdr=types.SimpleNamespace(call=call),
                                         models={'enu_sm1': None, 'iic': None, 'enu_sm3': None},
                                         engine=types.SimpleNamespace(run=lambda cmd, sequence: ran.append(sequence)))
    return fpsCmd, ran


REPLIES = {'peb led status': [('ledperiod', ['0', '100', '100000']), ('dutycycle', ['0.0', '6.5', '10.0'])],
           'enu_sm1 bia status': [('biaConfig', ['0', '1000', '153', '100'])],
           'enu_sm3 bia status': [('biaconfig', ['0', '1000', '102', '100'])]}


class Recorder:
    """A user command recording its warnings."""

    def __init__(self):
        self.warnings = []

    def warn(self, text):
        self.warnings.append(text)


def finalizing(sequence, failing=(), opdbFails=False):
    """Make sequence finalizable here: tail commands succeed, but those in failing; opdb may fail."""
    called = []

    def insertSequenceStatus(**kwargs):
        if opdbFails:
            raise RuntimeError('opdb down')

    sequence.engine = types.SimpleNamespace(opdb=types.SimpleNamespace(insertSequenceStatus=insertSequenceStatus,
                                                                       insertVisitSet=lambda *a, **k: None))
    sequence.visit = types.SimpleNamespace(unlock=lambda: None, visitId=1234)
    sequence.cmd = Recorder()
    for subCmd in sequence.tail:
        def callAndUpdate(cmd, subCmd=subCmd):
            called.append(subCmd.fullCmd)
            subCmd.cmdRet = CmdRet(int(subCmd.fullCmd in failing), [''], '')
        subCmd.callAndUpdate = callAndUpdate
    return called


def test_tailRunsWhenOpdbFails():
    """The tail runs, whole and once, when the status cannot be written to opdb; the failure is raised."""
    sequence = ramp()
    called = finalizing(sequence, opdbFails=True)
    with pytest.raises(RuntimeError):
        sequence.finalize()
    assert called == [subCmd.fullCmd for subCmd in sequence.tail]
    assert sequence.cmd.warnings == []


def test_failedRestoreIsNamed():
    """A step of the tail that fails is named in a warning."""
    sequence = ramp()
    called = finalizing(sequence, failing=('enu_sm2 bia power=40.0',))
    sequence.finalize()
    assert called == [subCmd.fullCmd for subCmd in sequence.tail]
    [warning] = sequence.cmd.warnings
    assert 'may not be restored' in warning and 'enu_sm2 bia power=40.0' in warning


def test_commandReadsTheSettingsFirst():
    """The settings to restore come from peb led status and the bia status of each enu iic knows."""
    actorCmd, ran = fpsCmd(REPLIES)
    cmd = Cmd()
    fpsCmdModule.FpsCmd.runClipLevelRamp(actorCmd, cmd)
    [sequence] = ran
    assert [subCmd.fullCmd for subCmd in sequence.tail][2:5] == [
        'peb led config ledperiod=100 dutycycle=6.5', 'enu_sm1 bia power=60.0', 'enu_sm3 bia power=40.0']


@pytest.mark.parametrize('missing', ['peb led status', 'enu_sm3 bia status'])
def test_commandFailsWithoutTheSettings(missing):
    """Nothing runs when the settings to restore cannot be read."""
    actorCmd, ran = fpsCmd({k: v for k, v in REPLIES.items() if k != missing})
    cmd = Cmd()
    fpsCmdModule.FpsCmd.runClipLevelRamp(actorCmd, cmd)
    assert ran == []
    assert [level for level, _ in cmd.replies] == ['f']
    assert missing in cmd.replies[0][1]
