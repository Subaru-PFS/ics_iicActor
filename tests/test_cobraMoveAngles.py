"""iic cobraMoveAngles: the fps command runs in the sequence's visit and builds a pfsConfig."""
import types

import ics.iicActor.sequenceList.fps as fpsSequenceList

CONFIG = dict(mcs=dict(exptime=4.8),
              illuminators=dict(doTurnOnIlluminator=False, cableBLampOn=False, useMcsBiaControl=True),
              maskFiles=dict(rootDir='/data/fps/maskFiles'))


class CmdKeys(dict):
    """Parsed command keywords, as opscore hands them over: name -> object with `values`."""

    def __init__(self, **keywords):
        super().__init__({name: types.SimpleNamespace(values=values) for name, values in keywords.items()})


def fpsSubCmd(cmdKeys):
    """The fps subcommand of an iic cobraMoveAngles given `cmdKeys`."""
    actor = types.SimpleNamespace(actorConfig=CONFIG)
    sequence = fpsSequenceList.CobraMoveAngles.fromCmdKeys(actor, cmdKeys, designId=0x1234)
    [subCmd] = [subCmd for subCmd in sequence.cmdList if subCmd.actor == 'fps']
    return subCmd


def test_visitIsPassed():
    subCmd = fpsSubCmd(CmdKeys(phi=[], angle=[4]))
    assert subCmd.parseVisit


def test_pfsConfigByDefault():
    args = fpsSubCmd(CmdKeys(phi=[], angle=[4])).cmdStr.split()
    assert args[:3] == ['cobraMoveAngles', 'phi', 'angle=4'], args
    assert 'genPfsConfig' in args, args
    assert f'designId={0x1234}' in args, args
    assert 'theta' not in args, args


def test_genPfsConfigKeywordIsAccepted():
    withKeyword = fpsSubCmd(CmdKeys(theta=[], angle=[-2], genPfsConfig=[])).cmdStr
    withoutKeyword = fpsSubCmd(CmdKeys(theta=[], angle=[-2])).cmdStr
    assert withKeyword == withoutKeyword


def test_mcsExptimeIsPassed():
    assert 'expTime=4.8' in fpsSubCmd(CmdKeys(phi=[], angle=[1])).cmdStr.split()


def test_maskFileIsPassed():
    args = fpsSubCmd(CmdKeys(phi=[], angle=[1], maskFile=['ENG_DATA_12'])).cmdStr.split()
    assert 'maskFile=/data/fps/maskFiles/ENG_DATA_12.csv' in args, args
