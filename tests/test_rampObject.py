"""Which sps exposures write their pfsConfig while their visit is prepared, and the obstime a ramp object gets."""
import types
from datetime import datetime, timedelta, timezone

import pytest

import ics.iicActor.sps.expose as exposeModule
from ics.iicActor.sequenceList.sps.science import RampObject
from ics.iicActor.sps.expose import SpsExpose
from ics.utils.sps.exposureTiming import ExposureTiming

EXPTIME = 1200.0
READ_TIME = 10.86
IRP_RATIO = 4
EXPOSURE_CONFIG = dict(ramp=dict(nReadMin=3, nExtraReadPerIrp={4: 4}, irpRatio=4, finalReadAtCcdRows={4: 0.8}),
                       timing=dict(h4StartupTime=8, ccdWipeTime=5, shutterTransientTime=1, ccdReadTime=41,
                                   exposureMargin=5))
# Ramp of EXPTIME, from the model above: 1200 // 10.86 + 3 + 4 = 117 reads, read k done 8 + (2 + k) * 10.86 s after
# the command; its middle is half-way between reads 1 and 117.
MID_RAMP = timedelta(seconds=8 + (2 + (1 + 117) / 2) * READ_TIME)
MADE_AT = '2026-11-25T12:29:53.000Z'
RESOLUTION = timedelta(milliseconds=1)  # obstime is truncated to the millisecond.


@pytest.fixture(autouse=True)
def exposureTiming(monkeypatch):
    """The sps.yaml exposure section, fixed."""
    monkeypatch.setattr(ExposureTiming, 'fromInstdata', classmethod(lambda cls: cls(EXPOSURE_CONFIG)))


class CmdKeys(dict):
    """Parsed command keywords, as opscore hands them over: name -> object with `values`."""

    def __init__(self, **keywords):
        super().__init__({name: types.SimpleNamespace(values=values) for name, values in keywords.items()})


class Cam(str):
    """A camera name with its arm and light source."""

    def __new__(cls, name):
        cam = super().__new__(cls, name)
        cam.arm = name[0]
        cam.lightSource = 'pfi'
        return cam


class Opdb:
    """Records the pfs_config_sps inserts."""

    def __init__(self):
        self.requestedAt = []

    def insertPfsConfigSps(self, requestedAt, **kwargs):
        self.requestedAt.append(requestedAt)


def engine():
    """What SpsExpose reaches through its sequence: keyRepo, opdb, and the actor with its active field."""
    activeField = types.SimpleNamespace(makePfsConfig=lambda visitId, **kwargs: pfsConfig())
    actor = types.SimpleNamespace(actorConfig=dict(pfsConfig=dict(maxDeltaINSROT=1.0)), models={},
                                  engine=types.SimpleNamespace(visitManager=types.SimpleNamespace(
                                      activeField=activeField)))
    keyRepo = types.SimpleNamespace(getSelectedCams=lambda cams: list(cams),
                                    getNirTiming=lambda cams: dict(h4ReadTime=READ_TIME, h4IrpRatio=IRP_RATIO))
    return types.SimpleNamespace(actor=actor, keyRepo=keyRepo, opdb=Opdb())


def attachEngine(sequence):
    """Give `sequence` the engine and identification makePfsConfig reads."""
    sequence.engine = engine()
    sequence.sequence_id = 75193
    sequence.getCmd = lambda: None
    return sequence


def rampObject():
    """iic ramp object exptime=1200 on n1 and n2, built as the command builds it."""
    spsConfig = types.SimpleNamespace(keysToCam=lambda cmdKeys, configDict=None: [Cam('b1'), Cam('n1'), Cam('n2')])
    iicActor = types.SimpleNamespace(actorConfig=dict(), spsConfig=spsConfig)
    return attachEngine(RampObject.fromCmdKeys(iicActor, CmdKeys(exptime=[EXPTIME])))


def standalone(exptype, exptime, cams):
    """An SpsExpose of exptype on its own sequence."""
    sequence = attachEngine(types.SimpleNamespace(cams=cams, isPfiExposure=False, forcePfsConfig=False, seqtype='test',
                                                  name='', comments='',
                                                  parseGroupId=lambda: -1, parseGroupName=lambda: ''))
    return SpsExpose(sequence, exptype, exptime=exptime, cams=cams)


def spsExpose(sequence):
    """The one sps expose of `sequence`."""
    [subCmd] = [subCmd for subCmd in sequence if isinstance(subCmd, SpsExpose)]
    return subCmd


def pfsConfig():
    return types.SimpleNamespace(visit=157058, visit0=157057, camMask=0, instStatusFlag=0, obstime=MADE_AT)


def recordWrites(spsExpose):
    """Replace spsExpose.writePfsConfig with a recorder, returning the list of obstimes written."""
    written = []
    spsExpose.writePfsConfig = lambda pfsConfig, doRaise=False: written.append(pfsConfig.obstime)
    return written


def makePfsConfig(spsExpose, monkeypatch):
    """Run spsExpose.makePfsConfig with the fits cards, versions and pfsConfig directory stubbed out."""
    monkeypatch.setattr(exposeModule.fits, 'getPfsConfigCards', lambda *args, **kwargs: [])
    monkeypatch.setattr(exposeModule, 'collectVersions', lambda models: dict())
    spsExpose.makePfsConfigPath = lambda pfsConfig: '/nowhere/pfsConfig.fits'
    return spsExpose.makePfsConfig()


def utc(obstime):
    return datetime.fromisoformat(obstime.replace('Z', '+00:00')).astimezone(timezone.utc)


def test_rampObjectExposesWithoutShutter():
    rampExpose = spsExpose(rampObject())
    assert 'noShutter' in rampExpose.cmdStr
    assert rampExpose.noShutter and rampExpose.exptime == EXPTIME


def test_expectedRampWindowFollowsTheTimingModel():
    rampExpose = spsExpose(rampObject())

    before = datetime.now(timezone.utc)
    firstRead, lastRead = rampExpose.expectedRampWindow()
    after = datetime.now(timezone.utc)

    assert before + timedelta(seconds=8 + 3 * READ_TIME) <= firstRead <= after + timedelta(seconds=8 + 3 * READ_TIME)
    assert lastRead - firstRead == timedelta(seconds=116 * READ_TIME)


def test_rampPfsConfigWrittenWhenMadeAtMidRamp(monkeypatch):
    """A ramp's pfsConfig is written as its visit is prepared, at mid-ramp; opdb keeps the time it was made."""
    rampExpose = spsExpose(rampObject())
    written = recordWrites(rampExpose)

    before = datetime.now(timezone.utc)
    makePfsConfig(rampExpose, monkeypatch)
    after = datetime.now(timezone.utc)

    [obstime] = written
    assert before + MID_RAMP - RESOLUTION <= utc(obstime) <= after + MID_RAMP
    assert rampExpose.sequence.engine.opdb.requestedAt == [MADE_AT]


def test_darkPfsConfigWrittenWhenMadeAsMade(monkeypatch):
    darkExpose = standalone('dark', 300.0, ['n1'])
    written = recordWrites(darkExpose)

    makePfsConfig(darkExpose, monkeypatch)

    assert written == [MADE_AT]


def test_shutteredObjectPfsConfigWaitsForSps(monkeypatch):
    # Negative control: a shuttered object is finalized by exposureTimings and fiberIllumination, not when made.
    objectExpose = standalone('object', 900.0, ['b1', 'n1'])
    written = recordWrites(objectExpose)

    pfsConfig = makePfsConfig(objectExpose, monkeypatch)

    assert written == [] and pfsConfig.obstime == MADE_AT
