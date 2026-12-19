"""iic fastRoach: one convergence of the cobras of a fresh black-dot design onto their dots."""
import types

import ics.iicActor.Commands.MiscCmd as miscCmdModule
import ics.iicActor.sequenceList.fps as fpsSequenceList
from ics.iicActor.utils.sequenceStatus import Flag

MOVE_TO_PFS_DESIGN = dict(exptime=4.8, nIteration=8, tolerance=0.005, noHome=False, twoStepsOff=False,
                          shortExpOff=False, noTweak=False, skipFiducialInterferenceCheck=False)
CONFIG = dict(moveToPfsDesign=MOVE_TO_PFS_DESIGN,
              fastRoach=dict(MOVE_TO_PFS_DESIGN, nIteration=10, noTweak=True, shortExpOff=True,
                             skipFiducialInterferenceCheck=True),
              illuminators=dict(doTurnOnIlluminator=False, cableBLampOn=False, useMcsBiaControl=True),
              maskFiles=dict(rootDir='/data/fps/maskFiles'))


class CmdKeys(dict):
    """Parsed command keywords, as opscore hands them over: name -> object with `values`."""

    def __init__(self, **keywords):
        super().__init__({name: types.SimpleNamespace(values=values) for name, values in keywords.items()})


class Cmd:
    """A user command recording its replies."""

    def __init__(self, **keywords):
        self.cmd = types.SimpleNamespace(keywords=CmdKeys(**keywords))
        self.replies = []

    def fail(self, text):
        self.replies.append(('f', text))


def fpsCommand(sequence):
    """The command string of the one fps subcommand of `sequence`."""
    [subCmd] = [subCmd for subCmd in sequence.cmdList if subCmd.actor == 'fps']
    return subCmd.cmdStr


def test_fastRoachConvergesWithItsOwnConfig():
    actor = types.SimpleNamespace(actorConfig=CONFIG)
    fastRoach = fpsSequenceList.FastRoach.fromCmdKeys(actor, CmdKeys(), designId=0x1234)
    assert fastRoach.seqtype == 'fastRoach'
    cmdStr = fpsCommand(fastRoach)
    assert cmdStr.startswith('moveToPfsDesign ') and f'designId={0x1234}' in cmdStr, cmdStr
    for key in ('iteration=10', 'tolerance=0.005', 'exptime=4.8', 'goHome', 'shortExpOff', 'noTweak',
                'skipFiducialInterferenceCheck'):
        assert key in cmdStr.split(), (key, cmdStr)
    assert 'twoStepsOff' not in cmdStr and 'maskFile' not in cmdStr, cmdStr

    # Negative control: a plain moveToPfsDesign keeps its own config.
    moveToPfsDesign = fpsSequenceList.MoveToPfsDesign.fromCmdKeys(actor, CmdKeys(), designId=0x1234)
    assert 'iteration=8' in fpsCommand(moveToPfsDesign).split()


def miscCmd(fpsReply):
    """A MiscCmd whose fps answers createBlackDotDesign with `fpsReply`; `misc.log` records what happens."""
    log = []

    def callFps(cmd, cmdStr, timeLim, failCmd=True):
        log.append(('fps', cmdStr))
        if fpsReply is None:
            cmd.fail('text="fps failed"')
            return None
        keyword = types.SimpleNamespace(name='fpsDesignId', values=[fpsReply])
        return types.SimpleNamespace(replyList=[types.SimpleNamespace(keywords=[keyword])])

    actor = types.SimpleNamespace(actorConfig=CONFIG,
                                  declareFpsDesign=lambda cmd, designId=None: log.append(('declare', designId)),
                                  engine=types.SimpleNamespace(
                                      run=lambda cmd, sequence, **kwargs: log.append(('run', sequence))))
    misc = miscCmdModule.MiscCmd(actor)
    misc._callFps = callFps
    misc._callDrp = lambda cmd, cmdStr, timeLim: log.append(('drp', cmdStr)) and False
    misc._stopFastRoach = lambda: log.append(('drp', 'stopFastRoach'))
    misc.log = log
    return misc


def test_fastRoachOnEveryWorkingCobra():
    misc = miscCmd('0x00000000abcdef01')
    misc._fastRoach(Cmd())
    assert misc.log[:2] == [('fps', 'createBlackDotDesign'), ('declare', 0xabcdef01)]
    [(__, fastRoach)] = misc.log[2:]
    assert isinstance(fastRoach, fpsSequenceList.FastRoach)
    assert f'designId={0xabcdef01}' in fpsCommand(fastRoach)


def test_fastRoachOnAMaskFile():
    """The mask goes to the convergence too, else fps would move the cobras out of it onto their dots."""
    misc = miscCmd('0x00000000abcdef01')
    misc._fastRoach(Cmd(maskFile=['someCobras']))
    [maskArg] = [arg for arg in misc.log[0][1].split() if arg.startswith('maskFile=')]
    assert maskArg.startswith('maskFile=/data/fps/maskFiles/someCobras'), misc.log
    [(__, fastRoach)] = misc.log[2:]
    assert maskArg in fpsCommand(fastRoach).split(), (maskArg, fpsCommand(fastRoach))


def test_fastRoachWithoutItsConfig():
    """An iic config without a fastRoach section is refused before any design is made."""
    misc = miscCmd('0x00000000abcdef01')
    misc.actor.actorConfig = {k: v for k, v in CONFIG.items() if k != 'fastRoach'}
    cmd = Cmd()
    misc._fastRoach(cmd)
    assert misc.log == [] and 'no fastRoach section' in cmd.replies[-1][1], (misc.log, cmd.replies)


def test_fastRoachStopsWhenFpsCannotCreateTheDesign():
    misc = miscCmd(None)
    cmd = Cmd()
    misc._fastRoach(cmd)
    assert misc.log == [('fps', 'createBlackDotDesign')] and cmd.replies, (misc.log, cmd.replies)


def fullCommands(sequence):
    """'actor cmdStr' of the subcommands of `sequence`'s main list, in order."""
    return [f'{subCmd.actor} {subCmd.cmdStr}' for subCmd in sequence.cmdList]


def withFastRoach(**fastRoach):
    """CONFIG with these keys added to its fastRoach section."""
    return types.SimpleNamespace(actorConfig=dict(CONFIG, fastRoach=dict(CONFIG['fastRoach'], **fastRoach)))


def test_fastRoachPostFrame():
    """postFrame follows the convergence with fps measureBlindMove: one frame of where the cobras ended."""
    actor = types.SimpleNamespace(actorConfig=CONFIG)
    fastRoach = fpsSequenceList.FastRoach.fromCmdKeys(actor, CmdKeys(postFrame=[]), designId=0x1234)
    commands = fullCommands(fastRoach)
    assert len(commands) == 2 and commands[0].startswith('fps moveToPfsDesign '), commands
    assert commands[1] == 'fps measureBlindMove', commands


def test_fastRoachPostFrameFromConfig():
    """The iic config sets the default; the flag adds the frame whatever the config says."""
    for config, keys, expected in ((dict(postFrame=True), CmdKeys(), True),
                                   (dict(postFrame=False), CmdKeys(), False),
                                   (dict(postFrame=True), CmdKeys(postFrame=[]), True),
                                   (dict(postFrame=False), CmdKeys(postFrame=[]), True),
                                   (dict(), CmdKeys(), False)):
        fastRoach = fpsSequenceList.FastRoach.fromCmdKeys(withFastRoach(**config), keys, designId=0x1234)
        assert (fullCommands(fastRoach)[1:] == ['fps measureBlindMove']) is expected, (config, keys)


def test_fastRoachPostFrameBeforeTheIlluminatorsGoOff():
    """The frame closes the main list; the illuminators go off in the tail, after it."""
    illuminators = dict(CONFIG['illuminators'], doTurnOnIlluminator=True)
    actor = types.SimpleNamespace(actorConfig=dict(CONFIG, illuminators=illuminators))
    fastRoach = fpsSequenceList.FastRoach.fromCmdKeys(actor, CmdKeys(postFrame=[]), designId=0x1234)
    assert fullCommands(fastRoach)[-1] == 'fps measureBlindMove', fullCommands(fastRoach)
    assert [f'{subCmd.actor} {subCmd.cmdStr}' for subCmd in fastRoach.tail] == ['mcs biaControl off', 'peb led off']


def test_fastRoachNoBlindMove():
    """noBlindMove stops the convergence at the landing depth; without it fps pushes as usual."""
    actor = types.SimpleNamespace(actorConfig=CONFIG)
    landing = fpsSequenceList.FastRoach.fromCmdKeys(actor, CmdKeys(), designId=0x1234, noBlindMove=True)
    assert 'noBlindMove' in fpsCommand(landing).split(), fpsCommand(landing)
    pushed = fpsSequenceList.FastRoach.fromCmdKeys(actor, CmdKeys(), designId=0x1234)
    assert 'noBlindMove' not in fpsCommand(pushed), fpsCommand(pushed)


def test_fastRoachLandingTraceIsNotAConvergenceParameter():
    """Neither the config's landingTrace section nor the flag reaches fps moveToPfsDesign."""
    actor = withFastRoach(landingTrace=dict(exptime=20, idDict=dict(arm='b,r')))
    for keys in (CmdKeys(), CmdKeys(landingTrace=[])):
        fastRoach = fpsSequenceList.FastRoach.fromCmdKeys(actor, keys, designId=0x1234, noBlindMove=True)
        assert 'landingTrace' not in fpsCommand(fastRoach), fpsCommand(fastRoach)


class LandingCmd(Cmd):
    """A user command recording its replies, finish and warn included."""

    def finish(self, text=''):
        self.replies.append((':', text))

    def warn(self, text):
        self.replies.append(('w', text))


class ScienceTrace:
    """Stands for the sps scienceTrace sequence, recording what it is built with."""
    seqtype = 'scienceTrace'

    def __init__(self, cams, lampsKeys, duplicate, windowKeys, **seqKeys):
        self.cams, self.lampsKeys, self.duplicate, self.seqKeys = cams, lampsKeys, duplicate, seqKeys
        self.status = types.SimpleNamespace(flag=Flag.INIT)
        self.subCmds = [types.SimpleNamespace(visitId=158116)]


def landingTraceMisc(monkeypatch, landingTrace=None, failed=(), pushFails=False, traceRaises=False,
                     failedTraces=()):
    """A MiscCmd for fastRoach landingTrace; the sequences of the types in `failed` do not complete, nor the
    traces commented as in `failedTraces`.

    `misc.log` records the fps commands, the sequences run and the cameras configDict asked for.
    """
    monkeypatch.setattr(miscCmdModule.calibSequenceList, 'ScienceTrace', ScienceTrace)
    misc = miscCmd('0x00000000abcdef01')
    fastRoachConfig = dict(CONFIG['fastRoach'])
    if landingTrace is not None:
        fastRoachConfig['landingTrace'] = landingTrace
    misc.actor.actorConfig = dict(CONFIG, fastRoach=fastRoachConfig)

    def keysToCam(cmdKeys, configDict=None):
        misc.log.append(('cams', configDict))
        return ['b1', 'r1']

    misc.actor.spsConfig = types.SimpleNamespace(keysToCam=keysToCam)

    def run(cmd, sequence, **kwargs):
        misc.log.append(('run', sequence))
        if traceRaises and sequence.seqtype == 'scienceTrace':
            raise RuntimeError('cameras busy')
        failedTrace = sequence.seqtype == 'scienceTrace' and sequence.seqKeys['comments'] in failedTraces
        sequence.status.flag = Flag.FAILED if sequence.seqtype in failed or failedTrace else Flag.FINISHED

    misc.actor.engine.run = run
    callFps = misc._callFps

    def callFpsOrFail(cmd, cmdStr, timeLim, failCmd=True):
        if pushFails and cmdStr == 'doBlindMove':
            misc.log.append(('fps', cmdStr))
            cmd.fail('text="fps failed"')
            return None
        return callFps(cmd, cmdStr, timeLim, failCmd=failCmd)

    misc._callFps = callFpsOrFail
    return misc


def steps(misc):
    """What the misc did, in order: fps commands and the seqtype of each sequence run."""
    return [(kind, entry if kind == 'fps' else entry.seqtype) for kind, entry in misc.log
            if kind in ('fps', 'run')]


TRACE_CONFIG = dict(exptime=20, idDict=dict(arm='b,r'))


def test_fastRoachLandingTrace(monkeypatch):
    """Convergence to the landing, a scienceTrace there with the config's halogen and cameras, then the push."""
    misc = landingTraceMisc(monkeypatch, TRACE_CONFIG)
    cmd = LandingCmd(landingTrace=[])
    misc._fastRoach(cmd)
    assert steps(misc) == [('fps', 'createBlackDotDesign'), ('run', 'fastRoach'), ('run', 'scienceTrace'),
                           ('fps', 'doBlindMove')], steps(misc)
    assert ('cams', TRACE_CONFIG['idDict']) in misc.log
    [fastRoach] = [entry for kind, entry in misc.log if kind == 'run' and entry.seqtype == 'fastRoach']
    assert 'noBlindMove' in fpsCommand(fastRoach).split()
    [trace] = [entry for kind, entry in misc.log if kind == 'run' and entry.seqtype == 'scienceTrace']
    assert trace.lampsKeys == dict(halogen=20) and trace.duplicate == 1, (trace.lampsKeys, trace.duplicate)
    assert cmd.replies[-1][0] == ':', cmd.replies


def test_fastRoachLandingTraceHalogenFromTheCommand(monkeypatch):
    misc = landingTraceMisc(monkeypatch, TRACE_CONFIG)
    misc._fastRoach(LandingCmd(landingTrace=[], halogen=[34.6]))
    [trace] = [entry for kind, entry in misc.log if kind == 'run' and entry.seqtype == 'scienceTrace']
    assert trace.lampsKeys == dict(halogen=35), trace.lampsKeys


def test_fastRoachLandingTraceWithoutAHalogenTimeMovesNothing(monkeypatch):
    misc = landingTraceMisc(monkeypatch)
    cmd = LandingCmd(landingTrace=[])
    misc._fastRoach(cmd)
    assert steps(misc) == [] and cmd.replies[-1][0] == 'f' and 'halogen' in cmd.replies[-1][1], cmd.replies


def test_fastRoachLandingTraceRefusesPostFrame(monkeypatch):
    misc = landingTraceMisc(monkeypatch, TRACE_CONFIG)
    cmd = LandingCmd(landingTrace=[], postFrame=[])
    misc._fastRoach(cmd)
    assert steps(misc) == [] and cmd.replies[-1][0] == 'f', cmd.replies


def test_fastRoachLandingTraceStopsWhenTheConvergenceFails(monkeypatch):
    misc = landingTraceMisc(monkeypatch, TRACE_CONFIG, failed=('fastRoach',))
    cmd = LandingCmd(landingTrace=[])
    misc._fastRoach(cmd)
    assert steps(misc) == [('fps', 'createBlackDotDesign'), ('run', 'fastRoach')], steps(misc)
    assert cmd.replies[-1][0] == 'f', cmd.replies


def test_fastRoachLandingTracePushesEvenWhenTheTraceFails(monkeypatch):
    """The push is what hides the fibres: a failed trace still ends with the cobras pushed."""
    misc = landingTraceMisc(monkeypatch, TRACE_CONFIG, failed=('scienceTrace',))
    cmd = LandingCmd(landingTrace=[])
    misc._fastRoach(cmd)
    assert steps(misc)[-1] == ('fps', 'doBlindMove'), steps(misc)
    assert cmd.replies[-1][0] == 'f' and 'pushed' in cmd.replies[-1][1], cmd.replies


def test_fastRoachLandingTraceFailsWhenThePushFails(monkeypatch):
    misc = landingTraceMisc(monkeypatch, TRACE_CONFIG, pushFails=True)
    cmd = LandingCmd(landingTrace=[])
    misc._fastRoach(cmd)
    assert steps(misc)[-1] == ('fps', 'doBlindMove') and cmd.replies[-1][0] == 'f', cmd.replies


def test_fastRoachLandingTracePushesWhenTheTraceCannotStart(monkeypatch):
    """A trace that raises before it runs still leaves the cobras pushed."""
    misc = landingTraceMisc(monkeypatch, TRACE_CONFIG, traceRaises=True)
    cmd = LandingCmd(landingTrace=[])
    misc._fastRoach(cmd)
    assert steps(misc)[-1] == ('fps', 'doBlindMove'), steps(misc)
    assert cmd.replies[-1][0] == 'f' and 'pushed' in cmd.replies[-1][1], cmd.replies


def traces(misc):
    """The comments of the traces run, in order."""
    return [entry.seqKeys['comments'] for kind, entry in misc.log if kind == 'run' and entry.seqtype == 'scienceTrace']


def test_fastRoachPostBlindTraceAfterTheLandingTrace(monkeypatch):
    misc = landingTraceMisc(monkeypatch, TRACE_CONFIG)
    cmd = LandingCmd(landingTrace=[], postBlindTrace=[])
    misc._fastRoach(cmd)
    assert steps(misc) == [('fps', 'createBlackDotDesign'), ('run', 'fastRoach'), ('run', 'scienceTrace'),
                           ('fps', 'doBlindMove'), ('run', 'scienceTrace')], steps(misc)
    assert traces(misc) == ['fastRoach landing depth', 'fastRoach after blind push'], traces(misc)
    assert cmd.replies[-1] == (':', 'text="fastRoach: converged, traced at the landing depth, pushed, '
                                    'traced after the push"'), cmd.replies


def test_fastRoachPostBlindTraceAlone(monkeypatch):
    """Without landingTrace the convergence pushes the cobras itself, and the trace follows it."""
    misc = landingTraceMisc(monkeypatch, TRACE_CONFIG)
    cmd = LandingCmd(postBlindTrace=[], halogen=[30])
    misc._fastRoach(cmd)
    assert steps(misc) == [('fps', 'createBlackDotDesign'), ('run', 'fastRoach'), ('run', 'scienceTrace')]
    [fastRoach] = [entry for kind, entry in misc.log if kind == 'run' and entry.seqtype == 'fastRoach']
    assert 'noBlindMove' not in fpsCommand(fastRoach).split()
    [trace] = [entry for kind, entry in misc.log if kind == 'run' and entry.seqtype == 'scienceTrace']
    assert trace.lampsKeys == dict(halogen=30) and trace.seqKeys['comments'] == 'fastRoach after blind push'
    assert cmd.replies[-1][0] == ':', cmd.replies


def test_fastRoachPostBlindTraceNotTakenWhenThePushFails(monkeypatch):
    misc = landingTraceMisc(monkeypatch, TRACE_CONFIG, pushFails=True)
    cmd = LandingCmd(landingTrace=[], postBlindTrace=[])
    misc._fastRoach(cmd)
    assert steps(misc)[-1] == ('fps', 'doBlindMove') and traces(misc) == ['fastRoach landing depth']
    assert cmd.replies[-1][0] == 'f', cmd.replies


def test_fastRoachPostBlindTraceNotTakenWhenTheConvergenceFails(monkeypatch):
    misc = landingTraceMisc(monkeypatch, TRACE_CONFIG, failed=('fastRoach',))
    cmd = LandingCmd(postBlindTrace=[])
    misc._fastRoach(cmd)
    assert steps(misc) == [('fps', 'createBlackDotDesign'), ('run', 'fastRoach')], steps(misc)
    assert cmd.replies[-1][0] == 'f', cmd.replies


def test_fastRoachPostBlindTraceFailing(monkeypatch):
    misc = landingTraceMisc(monkeypatch, TRACE_CONFIG, failedTraces=('fastRoach after blind push',))
    cmd = LandingCmd(landingTrace=[], postBlindTrace=[])
    misc._fastRoach(cmd)
    assert cmd.replies[-1] == ('f', 'text="fastRoach: post-blind trace not completed; the cobras were pushed"')


def test_fastRoachPostBlindTraceTakenWhenTheLandingTraceFails(monkeypatch):
    misc = landingTraceMisc(monkeypatch, TRACE_CONFIG, failedTraces=('fastRoach landing depth',))
    cmd = LandingCmd(landingTrace=[], postBlindTrace=[])
    misc._fastRoach(cmd)
    assert traces(misc) == ['fastRoach landing depth', 'fastRoach after blind push']
    assert cmd.replies[-1] == ('f', 'text="fastRoach: landing trace not completed; the cobras were pushed"')


def test_fastRoachPostBlindTraceWithoutAHalogenTimeMovesNothing(monkeypatch):
    misc = landingTraceMisc(monkeypatch)
    cmd = LandingCmd(postBlindTrace=[])
    misc._fastRoach(cmd)
    assert steps(misc) == [] and cmd.replies[-1][0] == 'f' and 'halogen' in cmd.replies[-1][1], cmd.replies


def withDrp(misc, fails=()):
    """`misc` with a drp that succeeds, except for the commands starting as in `fails`."""
    def callDrp(cmd, cmdStr, timeLim):
        misc.log.append(('drp', cmdStr))
        return not cmdStr.startswith(fails)

    misc._callDrp = callDrp
    return misc


def drpAndFps(misc):
    """The drp and fps commands, in order."""
    return [(kind, entry) for kind, entry in misc.log if kind in ('drp', 'fps')]


def test_fastRoachLandingTracePushesFromTheLandingFlux(monkeypatch):
    """drp calibrates during the convergence, extracts the landing trace, and fps pushes from its flux."""
    misc = withDrp(landingTraceMisc(monkeypatch, TRACE_CONFIG))
    cmd = LandingCmd(landingTrace=[])
    misc._fastRoach(cmd)
    assert drpAndFps(misc) == [('fps', 'createBlackDotDesign'), ('drp', 'startFastRoach'),
                               ('drp', 'fastRoachFlux visit=158116'), ('fps', 'doBlindMove fluxVisit=158116'),
                               ('drp', 'stopFastRoach')]
    assert [kind for kind, _ in misc.log if kind in ('drp', 'run')][:2] == ['drp', 'run'], misc.log
    assert cmd.replies[-1] == (':', 'text="fastRoach: converged, traced at the landing depth, '
                                    'pushed from the landing flux"'), cmd.replies


def test_fastRoachWithoutCalibrationPushesFromTheEstimate(monkeypatch):
    misc = withDrp(landingTraceMisc(monkeypatch, TRACE_CONFIG), fails=('startFastRoach',))
    misc._fastRoach(LandingCmd(landingTrace=[]))
    assert drpAndFps(misc)[-3:] == [('drp', 'startFastRoach'), ('fps', 'doBlindMove'), ('drp', 'stopFastRoach')], \
        drpAndFps(misc)


def test_fastRoachWithoutLandingFluxPushesFromTheEstimate(monkeypatch):
    misc = withDrp(landingTraceMisc(monkeypatch, TRACE_CONFIG), fails=('fastRoachFlux',))
    misc._fastRoach(LandingCmd(landingTrace=[]))
    assert drpAndFps(misc)[-3:] == [('drp', 'fastRoachFlux visit=158116'), ('fps', 'doBlindMove'),
                                    ('drp', 'stopFastRoach')]


def test_fastRoachWithoutLandingTraceAsksNothingOfDrp(monkeypatch):
    misc = withDrp(landingTraceMisc(monkeypatch, TRACE_CONFIG))
    misc._fastRoach(LandingCmd(postBlindTrace=[]))
    assert not [entry for kind, entry in misc.log if kind == 'drp'], misc.log


def test_aFailedLandingTraceIsNotExtracted(monkeypatch):
    misc = withDrp(landingTraceMisc(monkeypatch, TRACE_CONFIG, failedTraces=('fastRoach landing depth',)))
    misc._fastRoach(LandingCmd(landingTrace=[]))
    assert drpAndFps(misc)[-3:] == [('drp', 'startFastRoach'), ('fps', 'doBlindMove'), ('drp', 'stopFastRoach')], \
        drpAndFps(misc)


def test_drpReducesAgainWhenTheConvergenceFails(monkeypatch):
    misc = withDrp(landingTraceMisc(monkeypatch, TRACE_CONFIG, failed=('fastRoach',)))
    misc._fastRoach(LandingCmd(landingTrace=[]))
    assert drpAndFps(misc)[-2:] == [('drp', 'startFastRoach'), ('drp', 'stopFastRoach')], drpAndFps(misc)
