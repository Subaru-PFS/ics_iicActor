import logging
import os
import pathlib
import socket
from datetime import datetime, timedelta, timezone

import ics.utils.cmd as cmdUtils
import ics.utils.sps.fits as fits
import pfs.utils.pfsConfigUtils as pfsConfigUtils
import pfscore.gen2 as gen2
from ics.iicActor.utils import exception
from ics.iicActor.utils.pfsConfig.illumination import updateFiberStatus
from ics.iicActor.utils.subcmd import CmdRet, SubCmd
from ics.iicActor.utils.versions import collectVersions
from ics.iicActor.utils.visited import VisitedCmd
from ics.utils.fits import mhs as fitsMhs
from ics.utils.sps.exposureTiming import ExposureTiming
from opscore.utility.qstr import qstr
from pfs.datamodel import PfsConfig, InstrumentStatusFlag
from pfs.datamodel.utils import convertToIso8601Utc


def midExposure(start, end):
    """ISO-formatted UTC middle of the integration window from start to end, both timezone-aware datetimes."""
    return convertToIso8601Utc((start + (end - start) / 2).isoformat())


class SpsExpose(VisitedCmd):
    """Handle SPS exposure command specifics, including visit and pfsConfig management."""

    def __init__(self, sequence, exptype, mcsExposureBefore=None, **kwargs):
        self.exptype = exptype
        self.spsExptype = exptype[3:] if exptype[:3] == 'sci' else exptype
        super().__init__(sequence, 'sps', f'expose {self.spsExptype}', parseVisit=True, **kwargs)

        self.visit = None
        self.pfsConfig = None
        self.pfsConfigPath = None
        self.isPfsConfigFallback = False
        self.doWritePfsConfig = True
        self.mcsExposureBefore = mcsExposureBefore
        self.exptime = kwargs.get('exptime')
        self.noShutter = kwargs.get('noShutter', False)

        self.logger = logging.getLogger('spsExpose')

    @property
    def visitId(self):
        """Return visit ID or -1 if no visit is defined."""
        return -1 if self.visit is None else self.visit.visitId

    @property
    def cmdStrAndVisit(self):
        """Combine command string with visit and metadata."""
        allArgs = [self.cmdStr, f'{self.visitCmdArg}={self.visitId}']

        if self.pfsConfig is not None:
            allArgs.append(self.getMetadata())

        return ' '.join(allArgs).strip()

    @classmethod
    def specify(cls, sequence, exptype, exptime, cams, timeOffset=180, **kwargs):
        """Specify exposure command with timing limits."""
        timeLim = timeOffset + exptime
        exptime = exptime if exptime else None
        return cls(sequence, exptype, exptime=exptime, cams=cams, timeLim=timeLim, **kwargs)

    def _shouldForcePfsConfig(self):
        """Determine whether pfsConfig validation should be bypassed."""
        isNonScienceExp = self.exptype not in ['object', 'sciflat', 'sciarc']

        forcePfsConfig = (
                self.sequence.forcePfsConfig  # user explicitly requested to bypass pfsConfig checks
                or isNonScienceExp  # pfsConfig0 is not meaningful for these exposure types
        )
        return forcePfsConfig

    def getMetadata(self):
        """Format metadata argument."""
        designInfo = [f'0x{self.pfsConfig.pfsDesignId:016x}', qstr(self.pfsConfig.designName)]
        ids = list(map(str, [self.pfsConfig.visit0, self.sequence.sequence_id, self.sequence.parseGroupId()]))
        descriptions = [qstr(self.sequence.parseGroupName()), qstr(self.sequence.seqtype), qstr(self.sequence.name),
                        qstr(self.sequence.comments)]
        metadata = designInfo + ids + descriptions
        return f'metadata={",".join(metadata)}'

    def call(self, cmd):
        """Execute command with visit and return CmdRet object."""
        try:
            cmdRet = self.getVisitedCall(cmd)
        except gen2.FetchVisitFromGen2 as e:
            lastReply = str(e)
            cmdRet = CmdRet(1, [lastReply], lastReply)  # converting to a consistent output.

        return cmdRet

    def acquireVisit(self):
        """Take this exposure's visit and build its pfsConfig, ahead of the exposure itself.

        The visit stays locked until the exposure has run or been cancelled.
        """
        visit = self.visitManager.getVisit(caller='sps')
        visit.lock()

        try:
            self.prepareVisit(visit)
        except Exception:
            visit.unlock()
            raise

    def getVisitedCall(self, cmd):
        """Expose on the visit taken beforehand, then insert into visit_set and release it."""
        # sent without its checkReady, the exposure still needs a visit, it is just not checked.
        if self.visit is None:
            self.acquireVisit()

        try:
            if self.mcsExposureBefore and self.mcsExposureBefore['enabled'] and self.sequence.isPfiExposure:
                self.callMcsExposure(cmd, self.visit, **self.mcsExposureBefore)

            cmdRet = super().call(cmd)

            # Insert into visit_set in the database
            self.sequence.engine.opdb.insertVisitSet('sps', sequence_id=self.sequence.sequence_id,
                                                     pfs_visit_id=self.visitId)

            # Write pfsConfig if required, should not happen but let's be careful.
            if self.doWritePfsConfig:
                self.writePfsConfig(self.pfsConfig)

            # Release the visit as it is no longer active
            self.release()
        finally:
            self.visit.unlock()

        return cmdRet

    def cancel(self, cmd):
        """Cancel the exposure, giving back a visit already taken for it."""
        if self.visit is not None:
            self.release()
            self.visit.unlock()

        super().cancel(cmd)

    def callMcsExposure(self, cmd, visit, exptime, doFibreId, **kwargs):
        """Turn on/off illuminators and take MCS exposure."""
        doFibreIdArgs = 'doFibreId' if doFibreId else ''

        cmdList = [('sps', 'bia on', 10), ('peb', 'led on', 10),
                   ('mcs', f'expose object exptime={exptime} {doFibreIdArgs} frameId={visit.nextFrameId()}', 30),
                   ('sps', 'bia off', 10), ('peb', 'led off', 10)]

        # Just go through the script, note that it's no exception are raised, nor it's stopping.
        for actor, cmdStr, timeLim in cmdList:
            cmdVar = self.iicActor.cmdr.call(actor=actor, cmdStr=cmdStr, timeLim=timeLim)
            gen, status = (cmd.warn, 'FAILED') if cmdVar.didFail else (cmd.inform, 'OK')

            gen(f'text="Called {actor} {cmdStr} timeLim={timeLim} status={status}"')

    def prepareVisit(self, visit):
        """Prepare visit by setting it, generating keys, and verifying configuration."""
        self.visit = visit
        self.genKeys(self.sequence.getCmd())
        dINSROT = None

        # Manage lightSources for different exposure types
        if not self.visitManager.activeField:
            raise RuntimeError('No active pfsDesign is declared!')

        # ag tags its frames with the visit it was last given, so it is bumped on every visit.
        if self.sequence.isPfiExposure:
            self.iicActor.cmdr.call(actor='ag', cmdStr=f'autoguide reconfigure visit={self.visitId}', timeLim=10)

        if self.sequence.isPfiExposure and self.exptype == 'object':
            # Compute the change in INSROT since convergence.
            dINSROT = self.getDeltaINSROT()

        # Obtain and register pfsConfig
        self.pfsConfig = self.makePfsConfig(dINSROT=dINSROT)
        self.register()

    def getDeltaINSROT(self):
        """Compute the change in INSROT (instrument rotation) between the visit0 and the current visit."""
        try:
            # Retrieve the reference visit (visit0) for comparison
            visit0 = self.visitManager.activeField.getVisit0()
            # Compute the delta INSROT between now and visit0.
            dINSROT = self.sequence.engine.opdb.getDeltaINSROT(visit0, self.visitId)
        except (ValueError, TypeError, exception.OpDBFailure):
            # Handle cases where INSROT calculation fails
            dINSROT = float(fitsMhs.INVALID)

        return dINSROT

    def makePfsConfig(self, dINSROT=None):
        """Retrieve or create pfsConfig and ensure matching arms in sequence."""
        cards = fits.getPfsConfigCards(self.iicActor, self.sequence.getCmd(), self.visitId,
                                       expType=self.exptype, dINSROT=dINSROT,
                                       groupId=self.sequence.parseGroupId(), groupName=self.sequence.parseGroupName(),
                                       sequenceId=self.sequence.sequence_id, sequenceType=self.sequence.seqtype,
                                       sequenceName=self.sequence.name, sequenceComments=self.sequence.comments)

        selectedCams = self.sequence.engine.keyRepo.getSelectedCams(self.sequence.cams)
        camMask = PfsConfig.toCameraMask(selectedCams)

        forcePfsConfig = self._shouldForcePfsConfig()
        versions = collectVersions(models=self.iicActor.models)

        pfsConfig = self.visitManager.activeField.makePfsConfig(self.visitId,
                                                                cards=cards,
                                                                camMask=camMask,
                                                                forcePfsConfig=forcePfsConfig,
                                                                versions=versions,
                                                                isPfiExposure=self.sequence.isPfiExposure)

        # setting INSROT_MISMATCH in pfsConfig if dINSROT > threshold
        maxDeltaINSROT = self.iicActor.actorConfig['pfsConfig']['maxDeltaINSROT']
        if dINSROT not in {None, float(fitsMhs.INVALID)} and abs(dINSROT) > maxDeltaINSROT:
            pfsConfig.setInstrumentStatusFlag(InstrumentStatusFlag.INSROT_MISMATCH)

        # Create the pfsConfig directory of the visit day before the detectors, which create /data/raw/$DATE without
        # group write; the pfsConfig is written to this path even if the UTC day rolls over before the exposure ends.
        self.pfsConfigPath = self.makePfsConfigPath(pfsConfig)

        # Insert into opdb immediately, obstime still being the time the pfsConfig was made.
        self.sequence.engine.opdb.insertPfsConfigSps(pfs_visit_id=pfsConfig.visit, visit0=pfsConfig.visit0,
                                                     camMask=pfsConfig.camMask, instStatusFlag=pfsConfig.instStatusFlag,
                                                     requestedAt=pfsConfig.obstime)

        self.writeIfFinal(pfsConfig)

        return pfsConfig

    def writeIfFinal(self, pfsConfig):
        """Write pfsConfig before the exposure if sps will not update it.

        sps generates neither exposureTimings nor fiberIllumination for a bias, a dark or a noShutter exposure. The
        obstime of a noShutter exposure is set to the middle of its expected ramp, see expectedRampWindow; biases and
        darks keep the time the pfsConfig was made.
        """
        if self.noShutter:
            pfsConfig.obstime = midExposure(*self.expectedRampWindow())
        elif self.exptype not in ['bias', 'dark']:
            return

        self.writePfsConfig(pfsConfig, doRaise=True)

    def expectedRampWindow(self):
        """When the H4 ramp of a noShutter exposure commanded now takes its first and last read, as UTC datetimes.

        The ramp is sized and timed with the model sps uses, see ics.utils.sps.exposureTiming, and runs to its planned
        last read since no shutter close ends it.
        """
        nirTiming = self.sequence.engine.keyRepo.getNirTiming(self.sequence.cams)
        readTime, irpRatio = nirTiming['h4ReadTime'], nirTiming['h4IrpRatio']

        exposureTiming = ExposureTiming.fromInstdata()
        nRead = exposureTiming.nH4Read(self.exptime or 0, readTime, irpRatio)

        now = datetime.now(timezone.utc)
        return (now + timedelta(seconds=exposureTiming.h4ReadDoneTime(readTime, 1)),
                now + timedelta(seconds=exposureTiming.h4ReadDoneTime(readTime, nRead)))

    def setExposureTimings(self, startedAt, endedAt):
        """Set pfsConfig obstime to the middle of the integration window, given in ISO-formatted UTC."""
        if self.pfsConfig is None:
            return

        self.pfsConfig.obstime = midExposure(datetime.fromisoformat(startedAt), datetime.fromisoformat(endedAt))

    def updateFiberIllumination(self, status):
        """Update fiber illumination status based on configuration settings."""
        pfsConfigKnobs = self.iicActor.actorConfig['pfsConfig']
        updateFiberStatus(
            self.pfsConfig,
            fiberIlluminationStatus=status,
            doUpdateEngineeringFiberStatus=pfsConfigKnobs['doUpdateEngineeringFiberStatus'],
            doUpdateScienceFiberStatus=pfsConfigKnobs['doUpdateScienceFiberStatus']
        )
        self.writePfsConfig(self.pfsConfig)

    def makePfsConfigPath(self, pfsConfig):
        """Path to write pfsConfig to, creating its directory; in the local fallback directory if that fails."""
        try:
            return pfsConfigUtils.makePfsConfigDir(pfsConfig)
        except OSError as e:
            return self.fallbackPath(pfsConfig, pfsConfigUtils.getPfsConfigPath(pfsConfig), reason=e)

    def fallbackPath(self, pfsConfig, rawPath, reason):
        """Path of pfsConfig in the local fallback directory, warning why it is used.

        The fallback directory mirrors /data/raw: rawPath's $DATE/pfsConfig/<file> is kept under it.
        Raises OSError if that directory cannot be created either.
        """
        fallbackDir = self.iicActor.actorConfig['pfsConfig']['fallbackDir']
        filepath = os.path.join(fallbackDir, *pathlib.Path(rawPath).parts[-3:])
        os.makedirs(os.path.dirname(filepath), exist_ok=True)

        self.isPfsConfigFallback = True
        text = (f'{reason}: pfsConfig of visit {pfsConfig.visit} will be written to {socket.gethostname()}:{filepath}, '
                f'to be moved to /data/raw by hand')
        self.sequence.getCmd().warn(f'text={qstr(text)}')
        return filepath

    def writeOrFallback(self, pfsConfig):
        """Write pfsConfig to its path, or to the local fallback directory if that write fails."""
        try:
            pfsConfigUtils.writePfsConfig(pfsConfig, filepath=self.pfsConfigPath)
        except OSError as e:
            if self.isPfsConfigFallback:
                raise

            # a failed write can leave a partial file, which must not be taken for the pfsConfig.
            try:
                os.remove(self.pfsConfigPath)
            except OSError:
                pass

            self.pfsConfigPath = self.fallbackPath(pfsConfig, self.pfsConfigPath, reason=e)
            pfsConfigUtils.writePfsConfig(pfsConfig, filepath=self.pfsConfigPath)

    def writePfsConfig(self, pfsConfig, doRaise=False):
        """Write pfsConfig to disk and track with pfsConfig key, not generated for a pfsConfig in fallback directory."""
        if not self.doWritePfsConfig or pfsConfig is None:
            return

        # Save pfsConfig to disk
        try:
            self.writeOrFallback(pfsConfig)

            if not self.isPfsConfigFallback:
                self.iicActor.genPfsConfigKey(self.sequence.getCmd(), pfsConfig)

            self.doWritePfsConfig = False  # Prevent redundant writes
        except Exception as e:
            if doRaise:
                raise
            self.sequence.getCmd().warn(f'text={qstr(f"Failed to write {pfsConfig.filename} : {e}")}')
            return

        # inserted once the pfsConfig is written, obstime being final.
        try:
            self.sequence.engine.opdb.insertPfsConfigSpsObserved(pfs_visit_id=pfsConfig.visit,
                                                                 observedAt=pfsConfig.obstime)
        except Exception as e:
            text = f'Failed to insert pfs_config_sps_observed of visit {pfsConfig.visit} : {e}'
            self.sequence.getCmd().warn(f'text={qstr(text)}')

    def register(self):
        """Register current visit as active."""
        self.logger.info(f'Registering {self.visit.visitId:06d} : 0x{id(self):016x} in active visits.')
        self.visitManager.activeVisit[self.visitId] = self

    def release(self):
        """Release current visit from active list."""
        self.logger.info(f'Releasing {self.visit.visitId:06d} : 0x{id(self):016x} from active visits.')
        self.visitManager.activeVisit.pop(self.visitId, None)

    def abort(self, cmd):
        """Abort current exposure if visit is valid."""
        if self.visitId == -1:
            return

        cmdVar = self.iicActor.cmdr.call(actor='sps',
                                         cmdStr=f'exposure abort visit={self.visitId}',
                                         forUserCmd=cmd,
                                         timeLim=10)
        if cmdVar.didFail:
            cmd.warn(cmdUtils.formatLastReply(cmdVar))

    def finishNow(self, cmd):
        """Finish current exposure if visit is valid."""
        if self.visitId == -1:
            return

        cmdVar = self.iicActor.cmdr.call(actor='sps',
                                         cmdStr=f'exposure finish visit={self.visitId}',
                                         forUserCmd=cmd,
                                         timeLim=10)
        if cmdVar.didFail:
            cmd.warn(cmdUtils.formatLastReply(cmdVar))


class SpsCheckReady(SubCmd):
    """Check that an exposure's cameras are ready, then take that exposure's visit.

    Sent ahead of the exposure and of the lamps it uses, so whatever stops the exposure is
    found before a lamp is warmed for it. A failed check takes no visit; a visit taken is
    the exposure's own, given back if the exposure is cancelled.
    """

    def __init__(self, sequence, spsExpose, cams, doScienceCheck=False, skipBiaCheck=False):
        exptype = 'test' if sequence.doTest else spsExpose.spsExptype
        super().__init__(sequence, 'sps', f'checkReady {exptype}', cams=cams,
                         doScienceCheck=doScienceCheck, skipBiaCheck=skipBiaCheck)
        self.spsExpose = spsExpose

    def call(self, cmd):
        """Check the cameras, and take the exposure's visit only once they are ready."""
        cmdRet = super().call(cmd)

        if cmdRet.didFail:
            return cmdRet

        try:
            self.spsExpose.acquireVisit()
        except Exception as e:
            lastReply = str(e)
            return CmdRet(1, [lastReply], lastReply)

        return cmdRet
