import math
import os

import ics.iicActor.utils.translate as translate
import ics.utils.cmd as cmdUtils
from opscore.utility.qstr import qstr
from ics.iicActor.utils.visited import VisitedCmd, VisitedSequence

MAX_LED_DUTY_CYCLE = 10
"""Highest duty cycle (%) iic measureClipLevel drives the fiducial LEDs at."""

LED_STEPS_PER_PERCENT = 10.23
"""Steps of the peb LED duty cycle per percent: the board takes a whole number of steps."""

TARGET_MASK_MIN_ITERATIONS = 10
"""Least number of iterations of a convergence with a targetMaskFile, whose parked cobras ramp onto their dots."""


class FpsSequence(VisitedSequence):
    caller = 'fps'

    def __init__(self, *args, doTurnOnIlluminator=False, cableBLampOn=False, useMcsBiaControl=True, **kwargs):
        super().__init__(*args, **kwargs)

        if doTurnOnIlluminator:
            self.turnOnIlluminators(cableBLampOn, useMcsBiaControl)
            self.turnOffIlluminators(cableBLampOn, useMcsBiaControl)

    def turnOnIlluminators(self, cableBLampOn=False, useMcsBiaControl=True):
        """Turn on the cobra illuminators.

        With useMcsBiaControl, the bia is not turned on here, mcs is just allowed to drive it itself,
        eg turning it on just before integrating and off as soon as the exposure is over.
        """
        if useMcsBiaControl:
            self.add('mcs', 'biaControl on')
        else:
            self.add('sps', 'bia on')

        self.add('peb', 'led on')

        if cableBLampOn:
            self.add('dcb', 'power on cableB')

    def turnOffIlluminators(self, cableBLampOn=False, useMcsBiaControl=True):
        """Turn off the cobra illuminators."""
        if useMcsBiaControl:
            self.tail.add('mcs', 'biaControl off')
        else:
            self.tail.add('sps', 'bia off')

        self.tail.add('peb', 'led off')

        if cableBLampOn:
            self.tail.add('dcb', 'power off cableB')


class FrameIdsCmd(VisitedCmd):
    """A subcommand given the frameIds of the MCS exposures before it in its sequence, those whose frameId is
    allocated from the visit."""

    @property
    def cmdStrAndVisit(self):
        frameIds = [subCmd.frameId for subCmd in self.sequence.cmdList
                    if subCmd.actor == 'mcs' and subCmd.cmdHead == 'expose' and subCmd.parseFrameId]
        return f'{self.cmdStr} frameIds={",".join(str(frameId) for frameId in frameIds)}'


def checkRamp(exptime, nExposures, ledDutyCycle, biaPower):
    """Raise ValueError unless the exposure time is positive, there are two frames per level at least, and the
    two ramps have the same levels, two at least, every one higher than the one before, the LED duty cycle in
    (0, `MAX_LED_DUTY_CYCLE`] % and the bia power in (0, 100] %."""
    if not exptime > 0:
        raise ValueError(f'exptime {exptime} must be positive')
    if nExposures < 2:
        raise ValueError(f'nExposures {nExposures}: the clip level needs two frames per level at least')
    if len(ledDutyCycle) != len(biaPower) or len(ledDutyCycle) < 2:
        raise ValueError(f'ledDutyCycle {ledDutyCycle} and biaPower {biaPower} must give the same levels, two at least')
    for name, values, highest in (('ledDutyCycle', ledDutyCycle, MAX_LED_DUTY_CYCLE), ('biaPower', biaPower, 100)):
        if not all(0 < value <= highest for value in values):
            raise ValueError(f'{name} {values} must be in (0, {highest}] %')
        if any(after <= before for before, after in zip(values, values[1:])):
            raise ValueError(f'{name} {values} must rise at every level')


def replyKeys(cmdVar):
    """Keywords of the replies to a command, by lower case name."""
    return {name.lower(): key for name, key in cmdUtils.cmdVarToKeys(cmdVar).items()}


def ledSettings(keys):
    """Period (us) and duty cycle (%) the peb LEDs are on with, from the replies to peb led status.

    The board holds a whole number of steps, keeps the whole number below what it is given, and peb reports
    it to 0.1 %. The duty cycle returned is half a step above the lowest number of steps reported as that
    value, to 0.001 %: restored, it is reported the same, at most one step below what the board held.
    """
    reported = f'{float(keys["dutycycle"].values[1]):0.1f}'
    first = max(math.floor((float(reported) - 0.05) * LED_STEPS_PER_PERCENT), 0)
    steps = next((k for k in range(first, first + 3) if f'{k / LED_STEPS_PER_PERCENT:0.1f}' == reported),
                 round(float(reported) * LED_STEPS_PER_PERCENT))
    return int(keys['ledperiod'].values[1]), round((steps + 0.5) / LED_STEPS_PER_PERCENT, 3)


def biaPower(keys):
    """Power (%) an enu's bia is configured with, from the replies to its bia status, to 0.001 %: the enu
    takes the nearest of 255 steps."""
    return round(int(keys['biaconfig'].values[2]) * 100 / 255, 3)


class ClipLevelRamp(FpsSequence):
    """MCS frames at levels of the fiducial LEDs and the bia ramped up together, and the clip level of the MCS
    reads they give (mcs measureClipLevel).

    The tail turns the LEDs and the bia off, restores the LED period and duty cycle and the bia power of each
    enu found before the ramp, and turns the LEDs off again; it runs also when the sequence, or its
    finalization, fails, and a step of it that does not succeed is warned about by name.
    """
    seqtype = 'measureClipLevel'

    def __init__(self, exptime, nExposures, ledDutyCycle, biaPower, ledRestore, biaRestore, **fpsKeys):
        """
        Parameters
        ----------
        exptime : `float`
            MCS exposure time (s).
        nExposures : `int`
            MCS frames per level.
        ledDutyCycle, biaPower : `list` of `float`
            LED duty cycle (%) and bia power (%) of each level, dimmest first (see `checkRamp`).
        ledRestore : (`int`, `float`)
            LED period (us) and duty cycle (%) to restore; the ramp keeps the period.
        biaRestore : `dict`
            Bia power (%) to restore, by enu actor.
        """
        super().__init__(**fpsKeys)
        checkRamp(exptime, nExposures, ledDutyCycle, biaPower)
        ledPeriod, ledDutyCycleBefore = ledRestore

        for dutyCycle, power in zip(ledDutyCycle, biaPower):
            self.add('sps', 'bia on', power=power)
            self.add('peb', 'led config', ledperiod=ledPeriod, dutycycle=dutyCycle)
            self.add('peb', 'led on')
            for _ in range(nExposures):
                self.add('mcs', 'expose object', exptime=exptime, noCentroid=True, parseFrameId=True,
                         timeLim=60 + exptime)

        list.append(self, FrameIdsCmd(self, 'mcs', 'measureClipLevel', nExposures=nExposures, timeLim=300))

        restore = [self.instantiate('peb', 'led off'), self.instantiate('sps', 'bia off'),
                   self.instantiate('peb', 'led config', ledperiod=ledPeriod, dutycycle=ledDutyCycleBefore)]
        restore += [self.instantiate(enu, 'bia', power=power) for enu, power in sorted(biaRestore.items())]
        restore += [self.instantiate('peb', 'led off')]
        self.tail[:0] = restore

    def finalize(self):
        """Finalize as any sequence, then run what of the tail did not run, and warn about each step of the
        tail that did not succeed."""
        try:
            super().finalize()
        finally:
            cmd = self.getCmd()
            for subCmd in self.tail:
                if not subCmd.cmdRet.wasCalled:
                    try:
                        subCmd.callAndUpdate(cmd)
                    except Exception as e:
                        cmd.warn(f'text={qstr(f"{subCmd.fullCmd}: {e}")}')
            notDone = [subCmd.fullCmd for subCmd in self.tail if not subCmd.cmdRet.succeed]
            if notDone:
                failed = '; '.join(notDone)
                cmd.warn(f'text={qstr(f"tail steps that did not succeed, LED and bia may not be restored: {failed}")}')

    @classmethod
    def fromCmdKeys(cls, iicActor, cmdKeys, ledRestore, biaRestore):
        """Defining rules to construct ClipLevelRamp object."""
        seqKeys = translate.seqKeys(cmdKeys)
        config = iicActor.actorConfig['measureClipLevel']
        illuminators = translate.illuminatorKeys(iicActor.actorConfig)

        return cls(float(config['exptime']), int(config['nExposures']), list(config['ledDutyCycle']),
                   list(config['biaPower']), ledRestore, biaRestore, **illuminators, **seqKeys)


class BoresightLoop(FpsSequence):
    """The state required to run a boresight measurement loop.

    Basically, the Gen2 command knows about the telescope motion, and
    interleaves POPT2 rotations with requests to us to expose. At the
    end we are commanded to read the data and generate a new boresight.

    """
    seqtype = 'boresightLoop'

    def __init__(self, exptime, nExposures, **fpsKeys):
        super().__init__(**fpsKeys)

        self.exptime = exptime
        self.nExposures = nExposures

    @property
    def frameIds(self):
        """The MCS frames the loop exposed successfully."""
        return [int(cmdUtils.findCmdKeyValue(subCmd.cmdStr, 'frameId')) for subCmd in self.cmdList
                if subCmd.actor == 'mcs' and subCmd.cmdHead == 'expose' and subCmd.cmdRet.succeed]

    @classmethod
    def fromCmdKeys(cls, iicActor, cmdKeys):
        """Defining rules to construct BoresightLoop object."""
        seqKeys = translate.seqKeys(cmdKeys)

        exptime = translate.resolveMcsExptime(cmdKeys, iicActor.actorConfig)
        nExposures = cmdKeys['nExposures'].values[0] if 'nExposures' in cmdKeys else 2
        illuminators = translate.illuminatorKeys(iicActor.actorConfig)

        return cls(exptime, nExposures, **illuminators, **seqKeys)

    def addPosition(self):
        """Acquire data for a new boresight position."""
        for i in range(self.nExposures):
            self.append('mcs', 'expose object', exptime=self.exptime, frameId=self.visit.nextFrameId(), doFibreId=True)

    def addReduce(self, frameIds):
        """Close out the current boresight acquisition loop and process the data."""
        self.append('fps', 'calculateBoresight', frameIds=frameIds, writeToDB=True, timeLim=180)


class FpsLoop(FpsSequence):
    """Run an MCS+FPS loop, without moving cobras."""
    seqtype = 'fpsLoop'

    def __init__(self, exptime, cnt, **fpsKeys):
        super().__init__(**fpsKeys)

        timeLim = 30 + (15 + exptime) * cnt
        self.add('fps', 'testLoop', parseVisit=True, exptime=exptime, cnt=cnt, timeLim=timeLim)

    @classmethod
    def fromCmdKeys(cls, iicActor, cmdKeys):
        """Defining rules to construct FpsLoop object."""
        seqKeys = translate.seqKeys(cmdKeys)

        exptime = translate.resolveMcsExptime(cmdKeys, iicActor.actorConfig)
        cnt = cmdKeys['cnt'].values[0] if 'cnt' in cmdKeys else 1
        illuminators = translate.illuminatorKeys(iicActor.actorConfig)

        return cls(exptime, cnt, **seqKeys, **illuminators)


class MoveToPfsDesign(FpsSequence):
    """ fps MoveToPfsDesign command. """
    seqtype = 'moveToPfsDesign'

    def __init__(self, designId, nIteration, tolerance, exptime, noHome, twoStepsOff, shortExpOff, noTweak,
                 skipFiducialInterferenceCheck, maskFile=False, targetMaskFile=False, dotTarget=None,
                 dotLanding=None, dotCalib=None, aimLanding=False, noBlindMove=False, **fpsKeys):
        super().__init__(**fpsKeys)

        # The black-dot depths and calibration are fps's own unless a sequence names them.
        dotKeys = {name: value for name, value in (('dotTarget', dotTarget), ('dotLanding', dotLanding),
                                                   ('dotCalib', dotCalib))
                   if value is not None}

        # move to pfsDesign.
        self.add('fps', 'moveToPfsDesign', parseVisit=True, designId=designId, iteration=nIteration,
                 tolerance=tolerance, maskFile=maskFile, targetMaskFile=targetMaskFile, exptime=exptime,
                 goHome=not noHome, twoStepsOff=twoStepsOff,
                 shortExpOff=shortExpOff, noTweak=noTweak, skipFiducialInterferenceCheck=skipFiducialInterferenceCheck,
                 aimLanding=aimLanding, noBlindMove=noBlindMove, **dotKeys, timeLim=600)

    @classmethod
    def fromCmdKeys(cls, iicActor, cmdKeys, designId):
        seqKeys = translate.seqKeys(cmdKeys)

        maskFile = translate.getMaskFilePathFromCmd(cmdKeys, iicActor.actorConfig)
        if maskFile and not os.path.isfile(maskFile):
            raise ValueError(f'maskFile {maskFile} does not exist')
        targetMaskFile = False
        if 'targetMaskFile' in cmdKeys:
            targetMaskFile = translate.constructMaskFilePath(cmdKeys['targetMaskFile'].values[0],
                                                             iicActor.actorConfig)
            if not os.path.isfile(targetMaskFile):
                raise ValueError(f'targetMaskFile {targetMaskFile} does not exist')

        moveToPfsDesignConfig = translate.resolveCmdConfig(cmdKeys, iicActor.actorConfig, 'moveToPfsDesign')
        if targetMaskFile:
            moveToPfsDesignConfig['nIteration'] = max(TARGET_MASK_MIN_ITERATIONS, moveToPfsDesignConfig['nIteration'])
        illuminators = translate.illuminatorKeys(iicActor.actorConfig)

        return cls(designId, maskFile=maskFile, targetMaskFile=targetMaskFile, **moveToPfsDesignConfig, **seqKeys,
                   **illuminators)


class MoveToHome(FpsSequence):
    """ fps MoveToHome command."""
    seqtype = 'moveToHome'

    def __init__(self, exptime, designId, noMCSexposure=False, phi=False, theta=False, all=False, parseVisit=True,
                 **fpsKeys):
        super().__init__(**fpsKeys)

        # move cobras to home, not supposed to, but meh.
        self.add('fps', 'moveToHome', phi=phi, theta=theta, all=all,
                 parseVisit=parseVisit, exptime=exptime, designId=designId, noMCSexposure=noMCSexposure,
                 timeLim=120)

    @classmethod
    def fromCmdKeys(cls, iicActor, cmdKeys, designId):
        seqKeys = translate.seqKeys(cmdKeys)
        exptime = translate.resolveMcsExptime(cmdKeys, iicActor.actorConfig)

        noMCSexposure = 'noMCSexposure' in cmdKeys
        parseVisit = not noMCSexposure or 'genPfsConfig' in cmdKeys
        phi = 'phi' in cmdKeys
        theta = 'theta' in cmdKeys
        all = 'all' in cmdKeys or (not phi and not theta)

        illuminators = translate.illuminatorKeys(iicActor.actorConfig)

        return cls(exptime, designId, noMCSexposure, phi, theta, all, parseVisit, **seqKeys, **illuminators)


class NearDotConvergence(MoveToPfsDesign):
    seqtype = 'nearDotConvergence'

    @classmethod
    def fromCmdKeys(cls, iicActor, cmdKeys, designId):
        """Defining rules to construct NearDotConvergence object."""
        seqKeys = translate.seqKeys(cmdKeys)

        maskFile = translate.getMaskFilePathFromCmd(cmdKeys, iicActor.actorConfig)
        illuminators = translate.illuminatorKeys(iicActor.actorConfig)
        nearDotConvergenceConfig = translate.resolveCmdConfig(cmdKeys, iicActor.actorConfig, 'nearDotConvergence')
        return cls(designId, maskFile=maskFile, **nearDotConvergenceConfig, **seqKeys, **illuminators)


class FastRoach(MoveToPfsDesign):
    """A convergence of the cobras of a black-dot design onto their dots, with the fastRoach config.

    The maskFile goes to fps moveToPfsDesign too: fps sends every cobra it may move and the design
    leaves unassigned onto its black dot, so the cobras out of the mask would move otherwise.

    With postFrame, fps measureBlindMove follows the convergence: one MCS frame, the next of the same
    visit, without moving any cobra -- where every cobra ended after the blind moves.  No pfsConfig is
    made for it, and on real dots nothing else is recorded.

    With noBlindMove, the cobras stay at the landing depth, and fps doBlindMove pushes them later.
    """
    seqtype = 'fastRoach'

    def __init__(self, designId, postFrame=False, **kwargs):
        super().__init__(designId, **kwargs)

        if postFrame:
            self.add('fps', 'measureBlindMove', timeLim=60 + kwargs['exptime'])

    @classmethod
    def fromCmdKeys(cls, iicActor, cmdKeys, designId, noBlindMove=False):
        seqKeys = translate.seqKeys(cmdKeys)
        maskFile = translate.getMaskFilePathFromCmd(cmdKeys, iicActor.actorConfig)
        illuminators = translate.illuminatorKeys(iicActor.actorConfig)
        fastRoachConfig = translate.resolveCmdConfig(cmdKeys, iicActor.actorConfig, 'fastRoach')
        postFrame = bool(fastRoachConfig.pop('postFrame', False)) or 'postFrame' in cmdKeys
        # The quartz of iic fastRoach landingTrace, not a convergence parameter.
        fastRoachConfig.pop('landingTrace', None)
        return cls(designId, maskFile=maskFile, postFrame=postFrame, noBlindMove=noBlindMove, **fastRoachConfig,
                   **seqKeys, **illuminators)


class BlindMoveRun(MoveToPfsDesign):
    """A convergence on turned black dots, then the frame that measures its two blind moves.

    On a design whose dots are turned into view of MCS (fps createBlackDotDesign
    dotThetaOffset=), fps measureBlindMove records the landing and the push of every dot
    cobra in opdb cobra_blind_move, for fps calibrateBlindMove and validateBlindMove.
    """
    seqtype = 'blindMoveRun'

    configKeys = ('nIteration', 'tolerance', 'exptime', 'noHome', 'twoStepsOff', 'shortExpOff', 'noTweak',
                  'skipFiducialInterferenceCheck')
    """The keys of the calibrateBlindMove config section a run takes.  The run lands at fps'
    convergence.dotLanding and pushes to its dotTarget; the calibration and aimLanding are
    given per run."""

    def __init__(self, designId, exptime, **kwargs):
        super().__init__(designId, exptime=exptime, **kwargs)

        self.add('fps', 'measureBlindMove', timeLim=60 + exptime)


class DotCrossing(FpsSequence):
    """ fps cobraMoveSteps crossing loop. """
    seqtype = 'dotCrossing'

    def __init__(self, exptime, count, stepSize, **fpsKeys):
        super().__init__(**fpsKeys)

        if self.seqtype=='phiCrossing':
            stepSize = abs(stepSize)

        if not hasattr(self, 'motor'):
            raise AttributeError('DotCrossing subclasses must define motor')

        self.add('mcs', 'expose object', parseFrameId=True, exptime=exptime, doFibreId=True)

        for iterNum in range(count):
            self.add('fps', f'cobraMoveSteps {self.motor}', stepsize=stepSize)
            self.add('mcs', 'expose object', parseFrameId=True, exptime=exptime, doFibreId=True)

    @classmethod
    def fromCmdKeys(cls, iicActor, cmdKeys):
        """Defining rules to construct DotCrossing object."""
        seqKeys = translate.seqKeys(cmdKeys)

        illuminators = translate.illuminatorKeys(iicActor.actorConfig)
        dotCrossingConfig = translate.resolveCmdConfig(cmdKeys, iicActor.actorConfig, cls.seqtype)

        return cls(**dotCrossingConfig, **seqKeys, **illuminators)


class PhiCrossing(DotCrossing):
    motor = 'phi'
    seqtype = 'phiCrossing'


class ThetaCrossing(DotCrossing):
    motor = 'theta'
    seqtype = 'thetaCrossing'


class GenPfsConfigFromMcs(FpsSequence):
    """ fps MoveToPfsDesign command. """
    seqtype = 'genPfsConfigFromMcs'

    def __init__(self, exptime, designId, **fpsKeys):
        super().__init__(**fpsKeys)

        self.add('fps', 'genPfsConfigFromMcs', parseVisit=True, designId=designId, expTime=exptime)

    @classmethod
    def fromCmdKeys(cls, iicActor, cmdKeys, designId):
        """Defining rules to construct DotCrossing object."""
        seqKeys = translate.seqKeys(cmdKeys)

        exptime = translate.resolveMcsExptime(cmdKeys, iicActor.actorConfig)
        illuminators = translate.illuminatorKeys(iicActor.actorConfig)

        return cls(exptime, designId, **seqKeys, **illuminators)


class GenBlackDotsConfig(GenPfsConfigFromMcs):
    seqtype = 'genBlackDotsPfsConfig'


class CobraMoveAngles(FpsSequence):
    """ fps MotorOntimeSearch command. """
    seqtype = 'cobraMoveAngles'

    def __init__(self, phi, theta, angle, maskFile, genPfsConfig, exptime, designId, **fpsKeys):
        super().__init__(**fpsKeys)

        self.add('fps', f'cobraMoveAngles', phi=phi, theta=theta, angle=angle, maskFile=maskFile,
                 genPfsConfig=genPfsConfig, designId=designId)

    @classmethod
    def fromCmdKeys(cls, iicActor, cmdKeys, designId):
        """Defining rules to construct FpsLoop object."""
        seqKeys = translate.seqKeys(cmdKeys)

        phi = 'phi' in cmdKeys
        theta = 'theta' in cmdKeys
        angle = cmdKeys['angle'].values[0]
        maskFile = translate.getMaskFilePathFromCmd(cmdKeys, iicActor.actorConfig)

        genPfsConfig = 'genPfsConfig' in cmdKeys
        designId = designId if genPfsConfig else None
        exptime = translate.resolveMcsExptime(cmdKeys, iicActor.actorConfig)
        illuminators = translate.illuminatorKeys(iicActor.actorConfig)

        return cls(phi, theta, angle, maskFile, genPfsConfig, exptime, designId, **seqKeys, **illuminators)


class CobraMoveSteps(FpsSequence):
    """ fps MotorOntimeSearch command. """
    seqtype = 'cobraMoveSteps'

    def __init__(self, phi, theta, stepSize, maskFile, genPfsConfig, exptime, designId, **fpsKeys):
        super().__init__(**fpsKeys)

        self.add('fps', f'cobraMoveSteps', phi=phi, theta=theta, stepsize=stepSize, maskFile=maskFile)

        if genPfsConfig:
            self.add('fps', 'genPfsConfigFromMcs', parseVisit=True, designId=designId, expTime=exptime)

    @classmethod
    def fromCmdKeys(cls, iicActor, cmdKeys, designId):
        """Defining rules to construct FpsLoop object."""
        seqKeys = translate.seqKeys(cmdKeys)

        phi = 'phi' in cmdKeys
        theta = 'theta' in cmdKeys
        stepSize = cmdKeys['stepsize'].values[0]
        maskFile = translate.getMaskFilePathFromCmd(cmdKeys, iicActor.actorConfig)

        genPfsConfig = 'genPfsConfig' in cmdKeys
        exptime = translate.resolveMcsExptime(cmdKeys, iicActor.actorConfig)
        illuminators = translate.illuminatorKeys(iicActor.actorConfig)

        return cls(phi, theta, stepSize, maskFile, genPfsConfig, exptime, designId, **seqKeys, **illuminators)
