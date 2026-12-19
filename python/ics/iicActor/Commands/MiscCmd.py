import threading
from importlib import reload

import ics.iicActor.sequenceList.fps as fpsSequenceList
import ics.iicActor.sequenceList.misc as miscSequenceList
import ics.iicActor.sequenceList.sps as spsSequenceList
import ics.iicActor.sequenceList.sps.calib as calibSequenceList
import ics.iicActor.sps.sequence as spsSequence
import ics.iicActor.utils.lib as iicUtils
import ics.iicActor.utils.translate as translate
from ics.iicActor.utils.blindMoveCalibration import BlindMoveCalibration
from ics.iicActor.utils.thetaPhiScanRun import ThetaPhiScanRun
import ics.utils.cmd as cmdUtils
import opscore.protocols.keys as keys
import opscore.protocols.types as types
from ics.iicActor.utils.sequenceStatus import Flag
from ics.utils.threading import singleShot
from opscore.utility.qstr import qstr
from pfs.datamodel import InstrumentStatusFlag

reload(iicUtils)

reload(miscSequenceList)


MIN_ITERATION_RUNS = 3
"""Runs an iteration of calibrateBlindMove needs: fps calibrates no cobra on fewer by default."""

PROVISIONAL_MIN_RUNS = 2
"""Usable runs a cobra needs in the fit of an iteration that only aims the next one."""


class MiscCmd(object):

    def __init__(self, actor):
        # This lets us access the rest of the actor.
        self.actor = actor
        # The blind-move calibration of this session, see calibrateBlindMove, and the lock
        # one calibrateBlindMove command holds while it runs.
        self.blindMoveCalibration = None
        self.blindMoveLock = threading.Lock()
        # The thetaPhiScan angle of this session, see thetaPhiScan continue, and the lock one
        # thetaPhiScan command holds while it runs.
        self.thetaPhiScanRun = None
        self.thetaPhiScanLock = threading.Lock()

        # Declare the commands we implement. When the actor is started
        # these are registered with the parser, which will call the
        # associated methods when matched. The callbacks will be
        # passed a single argument, the parsed and typed command.
        #
        identArgs = '[<cam>] [<cams>] [<specNum>] [<specNums>] [<arm>] [<arms>]'
        commonArgs = f'{identArgs} [<duplicate>] {translate.seqArgs}'

        self.vocab = [
            ('fiberIdentification', f'[<fiberGroups>] {commonArgs}', self.fiberIdentification),
            ('dotRoach', f'[<exptime>] [<maskFile>] [@(hscLamps)] [<mode>] {identArgs} {translate.seqArgs}',
             self.dotRoach),
            ('fastRoach', f'[<maskFile>] [@postFrame] [@landingTrace] [@postBlindTrace] [<halogen>] {identArgs} '
                          f'{translate.seqArgs}',
             self.fastRoach),
            ('thetaPhiScan', 'start', self.startNewThetaPhiScan),
            ('thetaPhiScan', f'takeNextTheta [<groupId>] [<thetaAngle>] [<exptime>] {identArgs} {translate.seqArgs}',
             self.takeNextThetaPhiScan),
            ('thetaPhiScan', f'takeNextPhi [<groupId>] [<phiAngle>] [<exptime>] {identArgs} {translate.seqArgs}',
             self.takeNextPhiThetaScan),
            ('thetaPhiScan', 'continue [@noMove]', self.continueThetaPhiScan),
            ('declareHomeDesign', '[@skipGenVisit0]', self.declareHomeDesign),
            ('calibrateBlindMove', f'start [<nRuns>] [<nValidationRuns>] '
                                   f'[<dotThetaOffset>] [<maskFile>] {translate.seqArgs}',
             self.startBlindMoveCalibration),
            ('calibrateBlindMove', 'continue', self.continueBlindMoveCalibration),
            ('calibrateBlindMove', f'validate [<calibId>] [<nValidationRuns>] '
                                   f'[<dotThetaOffset>] [<maskFile>] {translate.seqArgs}',
             self.validateBlindMoveCalibration),
        ]

        # Define typed command arguments for the above commands.
        self.keys = keys.KeysDictionary("iic_misc", (1, 1),
                                        keys.Key('exptime', types.Float() * (1,), help='exptime list (seconds)'),
                                        keys.Key('duplicate', types.Int(), help='exposure duplicate (1 is default)'),
                                        keys.Key("cam", types.String() * (1,),
                                                 help='list of camera to take exposure from'),
                                        keys.Key("cams", types.String() * (1,),
                                                 help='list of camera to take exposure from'),
                                        keys.Key('specNum', types.Int() * (1,),
                                                 help='spectrograph module(s) to take exposure from'),
                                        keys.Key('specNums', types.Int() * (1,),
                                                 help='spectrograph module(s) to take exposure from'),
                                        keys.Key("arm", types.String() * (1,),
                                                 help='arm to take exposure from'),
                                        keys.Key("arms", types.String() * (1,),
                                                 help='arm to take exposure from'),
                                        keys.Key('name', types.String(), help='iic_sequence name'),
                                        keys.Key('comments', types.String(), help='iic_sequence comments'),
                                        keys.Key('groupId', types.Int(), help='optional groupId'),
                                        keys.Key('head', types.String() * (1,), help='cmdStr list to process before'),
                                        keys.Key('tail', types.String() * (1,), help='cmdStr list to process after'),
                                        keys.Key('maskFile', types.String() * (1,),
                                                 help='filename containing which fibers to expose.'),
                                        keys.Key('designId', types.Long(), help='selected nearDot designId'),
                                        keys.Key('fiberGroups', types.Int() * (1,),
                                                 help='which fiberGroups to identify 2->31'),
                                        keys.Key('mode', types.String() * (1,), help='mode for dotRoach'),
                                        keys.Key("thetaAngle", types.Int(), units='deg',
                                                 help="Designed theta angle (deg)"),
                                        keys.Key("phiAngle", types.Int(), units='deg',
                                                 help="Designed phi angle (deg)"),
                                        keys.Key('nRuns', types.Int() * (1,),
                                                 help='runs of each iteration at the operating point, '
                                                      'the first at the motor map'),
                                        keys.Key('nValidationRuns', types.Int(), help='validation runs'),
                                        keys.Key('dotThetaOffset', types.Float(), units='deg',
                                                 help='turn of the black dots about the cobra centres'),
                                        keys.Key('calibId', types.Int(), help='blind-move calibration'),
                                        keys.Key('halogen', types.Float(), help='quartz halogen lamp on time'),
                                        )

    @property
    def engine(self):
        return self.actor.engine

    def _runFpsCreateDesign(self, createDesignCmdStr):
        """Send createDesign command to fps actor and return the resulting designId."""
        cmdVar = self.actor.cmdr.call(actor='fps', cmdStr=createDesignCmdStr.strip(), timeLim=10)
        keys = cmdUtils.cmdVarToKeys(cmdVar)
        designId = int(keys['fpsDesignId'].values[0], 16)

        return designId

    def _callFps(self, cmd, cmdStr, timeLim, failCmd=True):
        """Send `cmdStr` to fps for `cmd`; the cmdVar, or None if it failed.

        The failure is reported on `cmd`, which is also failed with `failCmd`.
        """
        cmdVar = self.actor.cmdr.call(actor='fps', cmdStr=cmdStr, forUserCmd=cmd, timeLim=timeLim)
        if cmdVar.didFail:
            reason = qstr(f'fps {cmdStr} failed: {cmdUtils.interpretFailure(cmdVar)}')
            if failCmd:
                cmd.fail(f'text={reason}')
            else:
                cmd.warn(f'text={reason}')
            return None
        return cmdVar

    def _callDrp(self, cmd, cmdStr, timeLim):
        """Send `cmdStr` to drp for `cmd`; whether it succeeded.  A failure is warned about on `cmd`."""
        cmdVar = self.actor.cmdr.call(actor='drp', cmdStr=cmdStr, forUserCmd=cmd, timeLim=timeLim)
        if cmdVar.didFail:
            cmd.warn(f'text={qstr(f"drp {cmdStr} failed: {cmdUtils.interpretFailure(cmdVar)}")}')
            return False
        return True

    def _stopFastRoach(self):
        """Have drp reduce again after a fastRoach; a failure is warned about on the actor's bcast."""
        cmdVar = self.actor.cmdr.call(actor='drp', cmdStr='stopFastRoach', timeLim=10)
        if cmdVar.didFail:
            self.actor.bcast.warn(f'text={qstr(f"drp stopFastRoach failed: {cmdUtils.interpretFailure(cmdVar)}")}')

    @staticmethod
    def _traceVisit(trace):
        """The visit of the last exposure of `trace`, None if it took none."""
        visits = [subCmd.visitId for subCmd in trace.subCmds if getattr(subCmd, 'visitId', -1) != -1]
        return visits[-1] if visits else None

    def _declareTurnedDotDesign(self, cmd, cmdKeys, config):
        """Have fps create the black-dot design with its dots turned into view, and declare it.

        Returns
        -------
        `int` or None
            The designId; None once `cmd` has been failed.
        """
        offset = float(config['dotThetaOffset'])
        maskFileArgs = translate.getMaskFileArgsFromCmd(cmdKeys, self.actor.actorConfig)
        cmdVar = self._callFps(cmd, f'createBlackDotDesign dotThetaOffset={offset:g} '
                                    f'designName=blindMove_turned{offset:g} {maskFileArgs}'.strip(), 10)
        if cmdVar is None:
            return None
        designId = int(cmdUtils.cmdVarToKeys(cmdVar)['fpsDesignId'].values[0], 16)
        self.actor.declareFpsDesign(cmd, designId=designId)
        return designId

    def _runBlindMove(self, cmd, calibration, *, calibId, aimLanding):
        """One blind-move run, retried up to calibration.nRetries times; its visit, or None.

        calibId aims the push, and with aimLanding the landing, of every calibrated cobra;
        None aims nothing.  The run lands at fps' convergence.dotLanding and pushes to its
        convergence.dotTarget.
        """
        illuminators = translate.illuminatorKeys(self.actor.actorConfig)
        for attempt in range(calibration.nRetries + 1):
            run = fpsSequenceList.BlindMoveRun(calibration.designId,
                                               dotCalib='none' if calibId is None else calibId,
                                               aimLanding=aimLanding and calibId is not None,
                                               **calibration.runConfig, **calibration.seqKeys, **illuminators)
            self.engine.run(cmd, run, doFinish=False, failCmd=False)
            if run.status.flag == Flag.FINISHED:
                return run.visit.visitId
            # Only a run that failed is taken again; one aborted or finished by the operator,
            # or refused its resources, stops the command.
            if run.status.flag != Flag.FAILED or not cmd.alive:
                return None
            if attempt < calibration.nRetries:
                cmd.warn('text="blind-move run not completed, retrying"')
        return None

    def _fitBlindMove(self, cmd, visits, aimedThrough=None, minRuns=None):
        """Have fps measure a calibration on `visits`, aimed through calibration `aimedThrough`
        if not None, with fps' minRuns unless given; its id, or None."""
        cmdStr = f'calibrateBlindMove visits={",".join(map(str, visits))} operatingPoint'
        if aimedThrough is not None:
            cmdStr += f' priorCalib={aimedThrough}'
        if minRuns is not None:
            cmdStr += f' minRuns={minRuns}'
        cmdVar = self._callFps(cmd, cmdStr, 300, failCmd=False)
        if cmdVar is None:
            return None
        replyKeys = cmdUtils.cmdVarToKeys(cmdVar)
        if 'blindMoveCalibId' not in replyKeys:
            cmd.warn('text="fps calibrateBlindMove did not report blindMoveCalibId; is fps up to date?"')
            return None
        return int(replyKeys['blindMoveCalibId'].values[0])

    def _advanceBlindMoveCalibration(self, cmd, calibration):
        """Do every step of `calibration` not done yet, in order, and finish or fail `cmd`."""

        def stop(why):
            if cmd.alive:
                cmd.fail(f'text="{why}; {calibration}. iic calibrateBlindMove continue resumes here."')

        def runs(visits, planned, calibId):
            """Take the runs not taken yet, aimed through calibId; whether they all completed."""
            while len(visits) < planned:
                visit = self._runBlindMove(cmd, calibration, calibId=calibId, aimLanding=True)
                if visit is None:
                    return False
                visits.append(visit)
            return True

        for i, planned in enumerate(calibration.planned):
            if not runs(calibration.visits[i], planned, calibration.aimedThrough(i)):
                return stop(f'iteration {i + 1} run not completed')
            last = i == len(calibration.planned) - 1
            if calibration.fitted[i] is None:
                calibration.fitted[i] = self._fitBlindMove(cmd, calibration.visits[i],
                                                           aimedThrough=calibration.aimedThrough(i),
                                                           minRuns=None if last else PROVISIONAL_MIN_RUNS)
                if calibration.fitted[i] is None:
                    return stop(f'fps calibrateBlindMove failed on iteration {i + 1}')
                use = 'the session\'s calibration' if last else f'aims iteration {i + 2}'
                cmd.inform(f'text="iteration {i + 1}: blind-move calibration {calibration.fitted[i]} '
                           f'measured on visits {calibration.visits[i]}, {use}"')

        if not runs(calibration.validationVisits, calibration.nValidationRuns, calibration.calibId):
            return stop('validation run not completed')

        visits = ','.join(map(str, calibration.validationVisits))
        if self._callFps(cmd, f'validateBlindMove calibId={calibration.calibId} visits={visits}', 120,
                         failCmd=False) is None:
            if cmd.alive:
                cmd.fail(f'text="calibration {calibration.calibId} not validated on visits '
                         f'{calibration.validationVisits}; iic calibrateBlindMove validate takes new '
                         f'validation runs"')
            return
        calibration.validated = True
        cmd.finish(f'text="blind-move calibration {calibration.calibId} validated, now the default; '
                   f'{calibration}"')

    def _newBlindMoveCalibration(self, cmd, withCalibration, calibId=None):
        """A BlindMoveCalibration planned from the config and `cmd`, on a freshly declared design."""
        cmdKeys = cmd.cmd.keywords
        config = translate.resolveCmdConfig(cmdKeys, self.actor.actorConfig, 'calibrateBlindMove')

        nRuns = []
        if withCalibration:
            nRuns = config.get('nRuns', [4, 5])
            nRuns = [int(nRuns)] if isinstance(nRuns, int) else [int(n) for n in nRuns]
            if len(nRuns) < 2 or min(nRuns) < MIN_ITERATION_RUNS:
                cmd.fail(f'text="calibrateBlindMove: nRuns={",".join(map(str, nRuns))}: at least two '
                         f'iterations of {MIN_ITERATION_RUNS} runs or more are needed, one at the motor '
                         f'map and one aimed through its fit"')
                return None

        designId = self._declareTurnedDotDesign(cmd, cmdKeys, config)
        if designId is None:
            return None

        runConfig = {key: config[key] for key in fpsSequenceList.BlindMoveRun.configKeys}
        # Every run of the session in one sequence group.
        seqKeys = translate.seqKeys(cmdKeys)
        if seqKeys.get('groupId') is None:
            seqKeys['groupId'] = self.engine.requestGroupId('calibrateBlindMove')
        return BlindMoveCalibration(designId, runConfig, seqKeys, nRuns=nRuns,
                                    nValidationRuns=config.get('nValidationRuns', 2),
                                    nRetries=config.get('nRetries', 0), calibId=calibId)

    def _blindMoveCommand(self, cmd, step):
        """Run `step(cmd)` holding the calibrateBlindMove lock, or refuse if another holds it."""
        if not self.blindMoveLock.acquire(blocking=False):
            cmd.fail('text="a calibrateBlindMove command is already running"')
            return
        try:
            step(cmd)
        finally:
            self.blindMoveLock.release()

    @singleShot
    def startBlindMoveCalibration(self, cmd):
        """Start an operating-point blind-move calibration, see `BlindMoveCalibration`.

        No calibration enters it: the first iteration runs at the motor map.  A calibration
        that fails validation stays in opdb but does not become the default.
        """
        self._blindMoveCommand(cmd, self._startBlindMoveCalibration)

    def _startBlindMoveCalibration(self, cmd):
        calibration = self._newBlindMoveCalibration(cmd, withCalibration=True)
        if calibration is None:
            return
        self.blindMoveCalibration = calibration
        self._advanceBlindMoveCalibration(cmd, calibration)

    @singleShot
    def continueBlindMoveCalibration(self, cmd):
        """Resume the blind-move calibration of this session from its first step not done."""
        self._blindMoveCommand(cmd, self._continueBlindMoveCalibration)

    def _continueBlindMoveCalibration(self, cmd):
        calibration = self.blindMoveCalibration
        if calibration is None:
            cmd.fail('text="no blind-move calibration to continue; iic calibrateBlindMove start"')
            return
        if calibration.validated:
            cmd.fail(f'text="nothing to continue: {calibration}"')
            return
        self.actor.declareFpsDesign(cmd, designId=calibration.designId)
        self._advanceBlindMoveCalibration(cmd, calibration)

    @singleShot
    def validateBlindMoveCalibration(self, cmd):
        """New validation runs for this session's calibration, or for calibId=N on a new design."""
        self._blindMoveCommand(cmd, self._validateBlindMoveCalibration)

    def _validateBlindMoveCalibration(self, cmd):
        cmdKeys = cmd.cmd.keywords
        if 'calibId' in cmdKeys:
            previous = self.blindMoveCalibration
            if previous is not None and not previous.validated:
                cmd.warn(f'text="replacing the unfinished blind-move calibration ({previous})"')
            calibration = self._newBlindMoveCalibration(cmd, withCalibration=False,
                                                        calibId=int(cmdKeys['calibId'].values[0]))
            if calibration is None:
                return
            self.blindMoveCalibration = calibration
        else:
            calibration = self.blindMoveCalibration
            if calibration is None or calibration.calibId is None:
                cmd.fail('text="no fitted blind-move calibration to validate; give calibId="')
                return
            if 'dotThetaOffset' in cmdKeys or 'maskFile' in cmdKeys:
                cmd.fail('text="the session design is fixed; give calibId= to validate on a new one"')
                return
            # The validation plan, from the session's unless given.
            nRuns = (cmdKeys['nValidationRuns'].values[0] if 'nValidationRuns' in cmdKeys
                     else calibration.nValidationRuns)
            calibration.newValidation(nRuns)
            self.actor.declareFpsDesign(cmd, designId=calibration.designId)
        self._advanceBlindMoveCalibration(cmd, calibration)

    def fiberIdentification(self, cmd):
        """"""
        fiberIdentification = miscSequenceList.FiberIdentification.fromCmdKeys(self.actor, cmd.cmd.keywords)
        self.engine.runInThread(cmd, fiberIdentification)

    def genBlackDotsConfig(self, cmd):
        """"""
        cmdKeys = cmd.cmd.keywords

        maskFileArgs = translate.getMaskFileArgsFromCmd(cmdKeys, self.actor.actorConfig)
        designId = self._runFpsCreateDesign(f'createBlackDotDesign {maskFileArgs}')

        self.actor.declareFpsDesign(cmd, designId=designId)

        genPfsConfigFromMcs = fpsSequenceList.GenBlackDotsConfig.fromCmdKeys(self.actor, cmdKeys, designId=designId)
        self.engine.run(cmd, genPfsConfigFromMcs)

    @singleShot
    def fastRoach(self, cmd):
        """Converge every working cobra, or those of maskFile, onto its black dot in one convergence.

        With postFrame, then take one MCS frame of where they ended.  With landingTrace, the
        convergence stops at the landing depth, a scienceTrace is taken there, and fps doBlindMove
        then pushes the cobras to their target depth.  With postBlindTrace, a scienceTrace is taken
        once the cobras are pushed.

        With landingTrace, drp builds its fastRoach calibration while the cobras converge, and
        extracts the landing trace into dot_roach_flux, from which fps sizes the push; if drp
        fails, fps pushes from its own estimate.
        """
        self._fastRoach(cmd)

    def _fastRoachTrace(self, cmdKeys, comments):
        """A scienceTrace of fastRoach, commented `comments`.

        Its halogen time and cameras come from the command, else from fastRoach.landingTrace of the iic
        config: exptime, and idDict as keysToCam takes it.

        Raises
        ------
        ValueError
            Neither the command nor the config gives the halogen time.
        """
        traceConfig = self.actor.actorConfig['fastRoach'].get('landingTrace') or {}
        halogen = cmdKeys['halogen'].values[0] if 'halogen' in cmdKeys else traceConfig.get('exptime')
        if halogen is None:
            raise ValueError('no halogen time: give halogen=, or fastRoach.landingTrace.exptime in the iic config')
        cams = spsSequence.SpsSequence.keysToCam(self.actor, cmdKeys, configDict=traceConfig.get('idDict'))
        seqKeys = translate.seqKeys(cmdKeys)
        return calibSequenceList.ScienceTrace(cams, dict(halogen=int(round(halogen))), 1, translate.windowKeys(cmdKeys),
                                              name=seqKeys['name'], groupId=seqKeys['groupId'],
                                              comments=comments)

    def _runFastRoachTrace(self, cmd, trace, what):
        """Run `trace`; whether it completed.  One that cannot start is warned about, not raised."""
        try:
            self.engine.run(cmd, trace, doFinish=False, failCmd=False)
        except Exception as e:
            cmd.warn(f'text={qstr(f"fastRoach {what} trace not started: {e}")}')
            return False
        return trace.status.flag == Flag.FINISHED

    def _fastRoach(self, cmd):
        cmdKeys = cmd.cmd.keywords
        if 'fastRoach' not in self.actor.actorConfig:
            cmd.fail('text="no fastRoach section in the iic config (pfs_instdata iic.yaml)"')
            return

        landingTrace = 'landingTrace' in cmdKeys
        postBlindTrace = 'postBlindTrace' in cmdKeys
        if landingTrace:
            postFrame = 'postFrame' in cmdKeys or self.actor.actorConfig['fastRoach'].get('postFrame', False)
            if postFrame:
                cmd.fail('text="fastRoach: postFrame measures the push of the convergence, which landingTrace '
                         'moves after the trace; use one or the other"')
                return
        try:
            landing = self._fastRoachTrace(cmdKeys, 'fastRoach landing depth') if landingTrace else None
            postBlind = self._fastRoachTrace(cmdKeys, 'fastRoach after blind push') if postBlindTrace else None
        except Exception as e:
            cmd.fail(f'text={qstr(f"fastRoach trace: {e}")}')
            return

        maskFileArgs = translate.getMaskFileArgsFromCmd(cmdKeys, self.actor.actorConfig)
        cmdVar = self._callFps(cmd, f'createBlackDotDesign {maskFileArgs}'.strip(), 10)
        if cmdVar is None:
            return
        designId = int(cmdUtils.cmdVarToKeys(cmdVar)['fpsDesignId'].values[0], 16)
        self.actor.declareFpsDesign(cmd, designId=designId)

        fastRoach = fpsSequenceList.FastRoach.fromCmdKeys(self.actor, cmdKeys, designId=designId,
                                                          noBlindMove=landingTrace)
        fluxPush = landingTrace and self._callDrp(cmd, 'startFastRoach', 60)
        try:
            if not (landingTrace or postBlindTrace):
                self.engine.run(cmd, fastRoach)
                return

            self.engine.run(cmd, fastRoach, doFinish=False, failCmd=False)
            if fastRoach.status.flag != Flag.FINISHED:
                nothingPushed = ', nothing pushed' if landingTrace else ''
                cmd.fail(f'text="fastRoach: convergence not completed; no trace taken{nothingPushed}"')
                return

            done, failures = ['converged'], []
            if landingTrace:
                # The push is what hides the fibres: it runs whether the trace was taken or not.
                pushCmd = 'doBlindMove'
                if self._runFastRoachTrace(cmd, landing, 'landing'):
                    done.append('traced at the landing depth')
                    fluxVisit = self._traceVisit(landing) if fluxPush else None
                    if fluxVisit is not None and self._callDrp(cmd, f'fastRoachFlux visit={fluxVisit}', 300):
                        pushCmd = f'doBlindMove fluxVisit={fluxVisit}'
                else:
                    failures.append('landing trace not completed')
                if self._callFps(cmd, pushCmd, 60) is None:
                    return
                done.append('pushed from the landing flux' if pushCmd != 'doBlindMove' else 'pushed')
            if postBlindTrace:
                if self._runFastRoachTrace(cmd, postBlind, 'post-blind'):
                    done.append('traced after the push')
                else:
                    failures.append('post-blind trace not completed')

            if failures:
                cmd.fail(f'text="fastRoach: {"; ".join(failures)}; the cobras were pushed"')
                return
            cmd.finish(f'text="fastRoach: {", ".join(done)}"')
        finally:
            if landingTrace:
                self._stopFastRoach()

    @singleShot
    def dotRoach(self, cmd):
        """"""
        cmdKeys = cmd.cmd.keywords

        # defining all the sequence first.
        phiCrossingDesignId = self.engine.opdb.latestDesignIdMatchingName('phiCrossing-2022-06-19')

        # exptime in cmdKeys means SPS exptime but the sequence interpret it as MCS exptime, so we have to patch it.
        mcsExptime = self.actor.actorConfig['mcs']['exptime']
        illuminators = self.actor.actorConfig['illuminators']
        nearDotConvergenceConfig = {**self.actor.actorConfig['nearDotConvergence'], 'noHome': True}

        nearDotConvergence = fpsSequenceList.NearDotConvergence(phiCrossingDesignId,
                                                                **nearDotConvergenceConfig, **illuminators)
        # use pfiLamps by default.
        roaching = miscSequenceList.DotRoach if 'hscLamps' in cmdKeys else miscSequenceList.DotRoachPfiLamps
        roachingInit = miscSequenceList.DotRoachInit if 'hscLamps' in cmdKeys else miscSequenceList.DotRoachInitPfiLamps
        # now roaching is split in two steps.
        dotRoachInit = roachingInit.fromCmdKeys(self.actor, cmd.cmd.keywords)
        dotRoach = roaching.fromCmdKeys(self.actor, cmd.cmd.keywords)

        # first declare design and going home.
        homeDesignId = self.declareHomeDesign(cmd, doFinish=False)
        moveToHomeAll = fpsSequenceList.MoveToHome(exptime=mcsExptime, designId=homeDesignId, all=True, **illuminators)
        self.engine.run(cmd, moveToHomeAll, doFinish=False)

        if moveToHomeAll.status.flag != Flag.FINISHED:
            if cmd.alive:
                cmd.fail('text="moveToHome not completed, stopping here."')
            return

        # running dotRoach init to take reference flux.
        self.engine.run(cmd, dotRoachInit, doFinish=False)

        if dotRoachInit.status.flag != Flag.FINISHED:
            if cmd.alive:
                cmd.fail('text="dotRoachInit not completed, stopping here."')
            return

        # now declare phiCrossing design and  converge to near dot.
        self.actor.declareFpsDesign(cmd, designId=phiCrossingDesignId)
        self.engine.run(cmd, nearDotConvergence, doFinish=False)

        # something happened, convergence did not complete, we need to stop here.
        if nearDotConvergence.status.flag != Flag.FINISHED:
            if cmd.alive:
                cmd.fail('text="NearDotConvergence not completed, stopping here."')
            return

        # now proceed to with the actual roaching sequence.
        self.engine.run(cmd, dotRoach, doFinish=False)

        if dotRoach.status.flag != Flag.FINISHED:
            if cmd.alive:
                cmd.fail('text="dotRoach not completed, stopping here."')
            return

        self.genBlackDotsConfig(cmd)

    def startNewThetaPhiScan(self, cmd):
        """"""
        cmdKeys = cmd.cmd.keywords
        doContinue = 'continue' in cmdKeys
        groupName = cmdKeys['groupName'].values[0] if 'groupName' in cmdKeys else 'thetaPhiThroughputScan'
        try:
            groupId = self.engine.requestGroupId(groupName, doContinue=doContinue)
        except Exception as e:
            cmd.fail(f'text="{str(e)}"')
            return

        cmd.finish(f'groupId={groupId},{qstr(groupName)}')

    @singleShot
    def takeNextThetaPhiScan(self, cmd):
        self._thetaPhiScanCommand(cmd, lambda cmd: self._startThetaPhiScan(cmd, constantAxis='theta'))

    @singleShot
    def takeNextPhiThetaScan(self, cmd):
        self._thetaPhiScanCommand(cmd, lambda cmd: self._startThetaPhiScan(cmd, constantAxis='phi'))

    @singleShot
    def continueThetaPhiScan(self, cmd):
        """Resume the thetaPhiScan of this session from its first step not done.

        The cobras are moved to that step again before its trace.  With noMove they are left in place,
        which requires the current pfsConfig0 to be the one of that step's design.
        """
        self._thetaPhiScanCommand(cmd, self._continueThetaPhiScan)

    def _thetaPhiScanCommand(self, cmd, step):
        """Run `step(cmd)` holding the thetaPhiScan lock, or refuse if another holds it."""
        if not self.thetaPhiScanLock.acquire(blocking=False):
            cmd.fail('text="a thetaPhiScan command is already running"')
            return
        try:
            step(cmd)
        finally:
            self.thetaPhiScanLock.release()

    def _thetaPhiScanAngles(self, constantAxis):
        """(constantAngles, innerAngles) the config scans with `constantAxis` held, inner home included."""
        config = self.actor.actorConfig['thetaPhiScan']
        if constantAxis == 'theta':
            constantAngles, innerAngles = config['thetaAngles'], config['phiAngles']
            scanInnerHome = config['scanPhiHome']
        else:
            constantAngles, innerAngles = config['phiAngles'], config['thetaAngles']
            scanInnerHome = config['scanThetaHome']

        if scanInnerHome and 0 not in innerAngles:
            innerAngles = [innerAngles[0], 0] + innerAngles[1:]
        return list(constantAngles), list(innerAngles)

    def _remainingThetaPhiScanAngles(self, groupId, constantAxis):
        """Configured `constantAxis` angles not fully scanned yet under `groupId`, from opdb."""
        constantAngles, innerAngles = self._thetaPhiScanAngles(constantAxis)
        if constantAxis == 'theta':
            scanned = self.engine.opdb.getScannedThetaFromThetaPhiScanId(groupId, phiAngles=innerAngles)
        else:
            scanned = self.engine.opdb.getScannedPhiFromThetaPhiScanId(groupId, thetaAngles=innerAngles)
        return sorted(set(constantAngles) - set(scanned))

    def _startThetaPhiScan(self, cmd, constantAxis):
        cmdKeys = cmd.cmd.keywords
        constantAngleKey = f'{constantAxis}Angle'
        constantAngle = cmdKeys[constantAngleKey].values[0] if constantAngleKey in cmdKeys else None
        groupId = cmdKeys['groupId'].values[0] if 'groupId' in cmdKeys else None

        constantAngles, innerAngles = self._thetaPhiScanAngles(constantAxis)
        if groupId is None:
            groupId = self.engine.opdb.latestThetaPhiScanId()

        try:
            remainingAngles = self._remainingThetaPhiScanAngles(groupId, constantAxis)
            cmd.inform(f'text="thetaPhiScan groupId={groupId} remaining {constantAxis}Angles: '
                       f'{",".join(map(str, remainingAngles))}"')
        except Exception as e:
            cmd.warn(f'text="{str(e)}"')
            remainingAngles = None

        if constantAngle is None:
            if remainingAngles is None:
                cmd.fail(f'text="cannot determine remaining {constantAxis} angles for groupId={groupId}; '
                         f'pass {constantAngleKey}=<deg> explicitly"')
                return
            elif len(remainingAngles) == 0:
                cmd.finish(f'text="thetaPhiScan groupId={groupId} already covers all configured {constantAxis} angles '
                           f'({",".join(map(str, constantAngles))}); no further scan needed"')
                return
            constantAngle = remainingAngles[0]

        thetaPhiScanConfig = self.actor.actorConfig['thetaPhiScan']
        scienceTraceConfig = thetaPhiScanConfig['scienceTrace']
        __, duplicate = translate.spsExposureKeys(cmdKeys, doRaise=False)
        traceKeys = dict(cams=spsSequence.SpsSequence.keysToCam(self.actor, cmdKeys,
                                                                configDict=scienceTraceConfig['idDict']),
                         lampsKeys=dict(halogen=int(translate.resolveExptime(cmdKeys, scienceTraceConfig))),
                         duplicate=duplicate,
                         windowKeys=translate.windowKeys(cmdKeys, scienceTraceConfig))

        previous = self.thetaPhiScanRun
        if previous is not None and not previous.isDone:
            cmd.warn(f'text="replacing the unfinished {previous}"')

        run = ThetaPhiScanRun(groupId, constantAxis, constantAngle, innerAngles, traceKeys=traceKeys,
                              moveConfig=thetaPhiScanConfig['moveToPfsDesign'])
        self.thetaPhiScanRun = run
        cmd.inform(f'text="thetaPhiScan groupId={groupId} {constantAxis}Angle={constantAngle:d} deg START"')
        self._advanceThetaPhiScan(cmd, run)

    def _continueThetaPhiScan(self, cmd):
        run = self.thetaPhiScanRun
        if run is None:
            cmd.fail('text="no thetaPhiScan to continue; iic thetaPhiScan takeNextPhi|takeNextTheta"')
            return
        if run.isDone:
            cmd.fail(f'text="nothing to continue: {run}"')
            return
        noMove = 'noMove' in cmd.cmd.keywords
        if noMove:
            self._checkCobrasAt(run, run.nextStep)
        cmd.inform(f'text="continuing {run}{", cobras left in place" if noMove else ""}"')
        self._advanceThetaPhiScan(cmd, run, isContinued=True, noMove=noMove)

    def _checkCobrasAt(self, run, step):
        """Raise ValueError unless the current pfsConfig0 is a converged one of the design of `step`."""
        designId = run.designIds.get(step)
        activeField = self.engine.visitManager.activeField
        pfsConfig0 = activeField.pfsConfig0 if activeField else None

        if designId is None or pfsConfig0 is None or pfsConfig0.pfsDesignId != designId:
            current = 'no pfsConfig0' if pfsConfig0 is None else f'pfsConfig0 of 0x{pfsConfig0.pfsDesignId:016x}'
            target = 'no design yet' if designId is None else f'0x{designId:016x}'
            why = f'cobras are not at {step} ({target}), {current}'
        elif pfsConfig0.instStatusFlag & InstrumentStatusFlag.CONVERGENCE_FAILED:
            why = f'the convergence to {step} (0x{designId:016x}) failed'
        else:
            return
        raise ValueError(f'{why}: iic thetaPhiScan continue moves them there again')

    def _advanceThetaPhiScan(self, cmd, run, isContinued=False, noMove=False):
        """Do every step of `run` not done yet, in order, and finish or fail `cmd`.

        With `noMove`, the cobras are not moved for the first step.
        """
        mcsExptime = self.actor.actorConfig['mcs']['exptime']
        illuminators = self.actor.actorConfig['illuminators']

        def stop(why):
            if cmd.alive:
                cmd.fail(f'text={qstr(f"{why}; {run}. iic thetaPhiScan continue resumes here.")}')

        def ran(sequence):
            """Whether `sequence` ran to completion; a failure is only warned, `stop` fails `cmd`."""
            self.engine.run(cmd, sequence, doFinish=False, failCmd=False)
            return sequence.status.flag == Flag.FINISHED

        def trace(comments):
            return spsSequenceList.calib.ScienceTrace(run.traceKeys['cams'], run.traceKeys['lampsKeys'],
                                                      run.traceKeys['duplicate'], run.traceKeys['windowKeys'],
                                                      groupId=run.groupId, name=run.name, comments=comments)

        def moveTo(innerAngle):
            """Move the cobras to the design of `innerAngle`; why it failed, None if it did not."""
            try:
                return _moveTo(innerAngle)
            except Exception as e:
                return f'cobra move to {run.designName(innerAngle)} failed: {e}'

        def _moveTo(innerAngle):
            designName = run.designName(innerAngle)
            thetaAngle, phiAngle = run.angles(innerAngle)
            if innerAngle == 0:
                cmdStr = f'createHomeDesign {run.innerAxis} designName={designName}'
            else:
                cmdStr = (f'createThetaPhiScanDesign thetaAngle={thetaAngle:d} phiAngle={phiAngle:d} '
                          f'designName={designName}')

            cmdVar = self._callFps(cmd, cmdStr, 10, failCmd=False)
            if cmdVar is None:
                return f'fps {cmdStr} failed'
            designId = int(cmdUtils.cmdVarToKeys(cmdVar)['fpsDesignId'].values[0], 16)

            if innerAngle == 0:
                move = fpsSequenceList.MoveToHome(designId=designId, exptime=mcsExptime,
                                                  **{run.innerAxis: True}, **illuminators)
            else:
                move = fpsSequenceList.MoveToPfsDesign(designId=designId, **run.moveConfig, **illuminators)

            self.actor.declareFpsDesign(cmd, designId=designId)
            run.designIds[designName] = designId
            return None if ran(move) else f'cobra move to {designName} not completed'

        if not run.homeTraced:
            if not noMove:
                try:
                    homeDesignId = self.declareHomeDesign(cmd, doFinish=False)
                except Exception as e:
                    return stop(f'home design not declared: {e}')
                moveToHomeAll = fpsSequenceList.MoveToHome(exptime=mcsExptime, designId=homeDesignId, all=True,
                                                           **illuminators)
                run.designIds['cobraHome'] = homeDesignId
                if not ran(moveToHomeAll):
                    return stop('moveToHome not completed')
            noMove = False
            if not ran(trace('cobraHome')):
                return stop('cobraHome scienceTrace not completed')
            run.homeTraced = True

        elif isContinued and not noMove and run.remaining[0] == 0 and run.innerAngles.index(0) > 0:
            # Only the inner axis goes home at that step: the cobras are first put back on the constant
            # angle, through the inner angle scanned before it.
            previous = run.innerAngles[run.innerAngles.index(0) - 1]
            cmd.inform(f'text="moving back to {run.designName(previous)} before homing {run.innerAxis}"')
            why = moveTo(previous)
            if why is not None:
                return stop(why)

        for innerAngle in run.remaining:
            designName = run.designName(innerAngle)
            why = None if noMove else moveTo(innerAngle)
            noMove = False
            if why is not None:
                return stop(why)
            if not ran(trace(designName)):
                return stop(f'{designName} scienceTrace not completed')
            run.traced.append(innerAngle)
            cmd.inform(f'text="thetaPhiScan groupId={run.groupId} {run.constantAxis}Angle={run.constantAngle:d} deg '
                       f'{run.innerAxis}Angle={innerAngle:d} deg DONE"')

        cmd.inform(f'text="thetaPhiScan groupId={run.groupId} {run.constantAxis}Angle={run.constantAngle:d} deg '
                   f'FINISHED"')
        remainingAngles = self._remainingThetaPhiScanAngles(run.groupId, run.constantAxis)
        cmd.inform(f'text="thetaPhiScan groupId={run.groupId} remaining {run.constantAxis}Angles: '
                   f'{",".join(map(str, remainingAngles))}"')
        cmd.finish(f'nRemaining{run.constantAxis.capitalize()}s={len(remainingAngles)}')

    def declareHomeDesign(self, cmd, doFinish=True, genVisit0=True):
        """Create a fresh home design and declare it as the current FPS design."""
        cmdKeys = cmd.cmd.keywords

        genVisit0 = genVisit0 and 'skipGenVisit0' not in cmdKeys
        designId = self._runFpsCreateDesign(f'createHomeDesign all')
        self.actor.declareFpsDesign(cmd, designId, genVisit0=genVisit0)

        if doFinish:
            cmd.finish()

        return designId
