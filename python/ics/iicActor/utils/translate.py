import os

import ics.utils.sps.lamps.utils.lampState as lampState
import numpy as np

seqArgs = '[<name>] [<comments>] [@doTest] [@noDeps] [@returnWhenShutterClose] [@skipBiaCheck] [@forcePfsConfig] [<groupId>] [<head>] [<tail>]'


def seqKeys(cmdKeys):
    """ Identify which spectrograph(cameras) is required to take data. """
    name = cmdKeys['name'].values[0] if 'name' in cmdKeys else ''
    comments = cmdKeys['comments'].values[0] if 'comments' in cmdKeys else ''
    doTest = 'doTest' in cmdKeys
    noDeps = 'noDeps' in cmdKeys
    returnWhenShutterClose = 'returnWhenShutterClose' in cmdKeys
    skipBiaCheck = 'skipBiaCheck' in cmdKeys
    forcePfsConfig = 'forcePfsConfig' in cmdKeys
    head = cmdKeys['head'].values if 'head' in cmdKeys else None
    tail = cmdKeys['tail'].values if 'tail' in cmdKeys else None
    groupId = resolveGroupId(cmdKeys)

    return dict(name=name, comments=comments, doTest=doTest, noDeps=noDeps,
                returnWhenShutterClose=returnWhenShutterClose, skipBiaCheck=skipBiaCheck, forcePfsConfig=forcePfsConfig,
                head=head, tail=tail, groupId=groupId, cmdKeys=cmdKeys)


def resolveGroupId(cmdKeys):
    """Resolve groupId from command keys, supporting -1 as the latest."""
    groupId = int(cmdKeys['groupId'].values[0]) if 'groupId' in cmdKeys else None

    if groupId == -1:
        pass
    elif groupId is not None and groupId < 0:
        raise ValueError(f"Invalid groupId: {groupId}. Use -1 for latest or a non-negative integer (>= 0).")

    return groupId


def spsExposureKeys(cmdKeys, doRaise=True, defaultDuplicate=1):
    """ Identify which spectrograph(cameras) is required to take data. """

    if 'exptime' not in cmdKeys and doRaise:
        raise KeyError('exptime must be specified')

    exptime = cmdKeys['exptime'].values if 'exptime' in cmdKeys else None
    duplicate = cmdKeys['duplicate'].values[0] if 'duplicate' in cmdKeys else defaultDuplicate
    return exptime, duplicate


def toIisArg(name):
    """The command keyword carrying the IIS time of `name`."""
    return f'iis{name.capitalize()}'


def iisKeys(cmdKeys):
    """Requested IIS lamp on-times, in seconds, keyed by lamp name.

    Empty when no IIS lamp was asked for.
    """
    return {name: int(round(cmdKeys[toIisArg(name)].values[0])) for name in lampState.allLamps
            if toIisArg(name) in cmdKeys}


def timedLampsCmdStr(timedLamps):
    """Turn lamp on-times, in seconds, into a lamps prepare command.

    Lamps set to 0 are ignored.  Returns whether any lamp remains, the longest on-time in
    seconds, and the command string.
    """
    exptime = 0.0
    lamps = []

    for lamp in lampState.allLamps:
        if timedLamps.get(lamp):
            exptime = max(exptime, timedLamps[lamp])
            lamps.append(f'{lamp}={timedLamps[lamp]}')

    return len(lamps) != 0, exptime, f'prepare {" ".join(lamps)}'


# Lamps warmed once and lit for the whole run, see TimedLampsSequence.expose.
SLOW_LAMPS = ('hgcd', 'hgar')


def capToSlowLamp(lampTimes):
    """Cap every lamp time, in seconds, to the time of the slow lamp among them, if any.

    The slow lamp sets the exposure time, so no lamp is asked for longer than it.
    """
    slowTimes = [lampTimes[lamp] for lamp in SLOW_LAMPS if lampTimes.get(lamp)]
    if not slowTimes:
        return lampTimes
    cap = min(slowTimes)
    return {lamp: min(secs, cap) for lamp, secs in lampTimes.items()}


def lampsKeys(cmdKeys):
    """
    Build lamp timing dictionary from cmdKeys.

    With HgCd or HgAr (`SLOW_LAMPS`), a longer lamp is capped to its time, on pfilamps and IIS
    separately.

    If 'doShutterTiming' is set, a fixed overhead (5 s) is added to all lamp
    durations so lamps stay ON slightly longer than the shutter exposure.

    In that mode:
        lampOnTime = requestedTime + overhead
        shutterTiming = max(requestedTime)

    Note: keys already include the overhead, so
        max(requested + overhead) - overhead = max(requested)

    If 'doShutterTiming' is not set:
        overhead = 0 and shutterTiming = 0.

    Raises ValueError if no lamp timing is specified.
    """

    doShutterTiming = 'doShutterTiming' in cmdKeys
    overHead = 5 if doShutterTiming else 0

    def lampOnTimes(requested):
        # a lamp asked for 0 s stays off, the overhead does not light it.
        capped = capToSlowLamp({name: int(round(secs)) for name, secs in requested.items()})
        return {name: secs + overHead if secs > 0 else 0 for name, secs in capped.items()}

    keys = lampOnTimes({name: cmdKeys[name].values[0] for name in lampState.allLamps if name in cmdKeys})
    iisKeys = lampOnTimes({name: cmdKeys[toIisArg(name)].values[0] for name in lampState.allLamps
                           if toIisArg(name) in cmdKeys})

    if not (keys or iisKeys):
        raise ValueError('no lamps has been specified')

    keys['shutterTiming'] = max([0] + [secs - overHead for secs in list(keys.values()) + list(iisKeys.values())
                                       if secs]) if doShutterTiming else 0
    keys['iis'] = iisKeys

    return keys


def dcbKeys(cmdKeys, forceHalogen=False):
    """"""
    switchOn = ','.join(cmdKeys['switchOn'].values) if 'switchOn' in cmdKeys else None
    switchOff = ','.join(cmdKeys['switchOff'].values) if 'switchOff' in cmdKeys else None
    # overriding if forceHalogen.
    switchOn = 'halogen' if forceHalogen and 'noLampCtl' not in cmdKeys else switchOn
    switchOff = 'halogen' if forceHalogen and 'switchOff' in cmdKeys else switchOff

    warmingTime = cmdKeys['warmingTime'].values[0] if 'warmingTime' in cmdKeys else None
    doForce = 'force' in cmdKeys

    timeLim = None if switchOn is None else 90
    timeLim = max(timeLim, warmingTime + 30) if warmingTime is not None else timeLim

    dcbOn = dict(on=switchOn, warmingTime=warmingTime, force=doForce, timeLim=timeLim)
    dcbOff = dict(off=switchOff)

    return dcbOn, dcbOff


def resolveKeys(cmdKeys, configDict, *keys, default=None):
    """Return dict of keys resolved from cmdKeys, then configDict, else default."""
    resolved = dict()

    for key in keys:
        if key in cmdKeys:
            values = cmdKeys[key].values
            if len(values) == 0:
                values = True
            elif len(values) == 1:
                values = values[0]
            resolved[key] = values

        elif configDict and key in configDict:
            resolved[key] = configDict[key]
        else:
            resolved[key] = default

    return resolved


def resolveKey(cmdKeys, configDict, key, default=None):
    """Return single key resolved from cmdKeys, then configDict, else default."""
    return resolveKeys(cmdKeys, configDict, key, default=default)[key]


def resolveAllKeys(cmdKeys, configDict, default=None):
    """Return dict resolving all configDict keys from cmdKeys, then configDict, else default."""
    if not configDict:
        return dict()
    return resolveKeys(cmdKeys, configDict, *configDict.keys(), default=default)


def resolveCmdConfig(cmdKeys, actorConfig, sectionName, default=None):
    """Return config section resolved from cmdKeys, then actorConfig[sectionName], else default."""
    configDict = actorConfig.get(sectionName, {})
    return resolveAllKeys(cmdKeys, configDict, default=default)


def resolveExptime(cmdKeys, configDict):
    """Return exptime resolved from command or configDict."""
    return resolveKey(cmdKeys, configDict, 'exptime')


def resolveMcsExptime(cmdKeys, actorConfig):
    """Return MCS exposure time resolved from command or actorConfig."""
    return resolveExptime(cmdKeys, actorConfig['mcs'])


def illuminatorKeys(actorConfig, requiredState=True):
    base = actorConfig['illuminators']
    illuminators = {**base,
                    'doTurnOnIlluminator': base['doTurnOnIlluminator'] and requiredState,
                    'cableBLampOn': base['cableBLampOn'] and requiredState}

    return illuminators


def windowKeys(cmdKeys, configDict=None):
    """Resolve window and row binning keys from cmdKeys first, then configDict."""
    resolved = resolveKeys(cmdKeys, configDict, 'window', 'blueWindow', 'redWindow', 'rowbin')
    filtered = {k: v for k, v in resolved.items() if v is not None}  # remove undefined values
    return filtered


def ditheredFlatsKeys(cmdKeys):
    [start, stop, step] = cmdKeys['pixelRange'].values if 'pixelRange' in cmdKeys else [-6, 6, 0.3]
    nPositions = round((stop - start) / step + 1)
    positions = np.linspace(start, stop, nPositions).round(2)
    return positions


def fiberProfilesKeys(cmdKeys):
    [start, stop, step] = cmdKeys['pixelRange'].values if 'pixelRange' in cmdKeys else [-0.4, 0.4, 0.2]
    nPositions = round((stop - start) / step + 1)
    positions = np.linspace(start, stop, nPositions).round(2)
    return positions


def detThroughFocusKeys(cmdKeys):
    [start, stop, num] = cmdKeys['position'].values
    tilt = np.array(cmdKeys['tilt'].values) if 'tilt' in cmdKeys else np.zeros(3)
    positions = np.array([np.linspace(start, stop - np.max(tilt), num=int(num)), ] * 3).transpose() + tilt
    return positions.round(2)


def slitThroughFocusKeys(cmdKeys):
    [start, stop, num] = cmdKeys['position'].values
    positions = np.linspace(start, stop, int(num)).round(2)
    return positions


def constructMaskFilePath(maskFile, actorConfig):
    """
    Construct the file path for a given mask file.

    Parameters
    ----------
    maskFile : str
        Name of the mask file.
    actorConfig : dict
        Actor configuration dictionary.

    Returns
    -------
    str
        File path for the mask file.
    """
    return os.path.join(actorConfig['maskFiles']['rootDir'], f'{maskFile}.csv')


def getMaskFilePathFromCmd(cmdKeys, actorConfig):
    """
    Get the file path for the mask file from command-line arguments.

    Parameters
    ----------
    cmdKeys : dict
        Dictionary of command-line arguments.
    actorConfig : dict
        Actor configuration dictionary.

    Returns
    -------
    str
        File path for the mask file.
    """
    return constructMaskFilePath(cmdKeys['maskFile'].values[0], actorConfig) if 'maskFile' in cmdKeys else False


def getMaskFileArgsFromCmd(cmdKeys, actorConfig):
    """
    Get the command-line arguments for the mask file.

    Parameters
    ----------
    cmdKeys : dict
        Dictionary of command-line arguments.
    actorConfig : dict
        Actor configuration dictionary.

    Returns
    -------
    str
        Command-line arguments for the mask file.
    """
    maskFilePath = getMaskFilePathFromCmd(cmdKeys, actorConfig)
    maskFileArgs = f'maskFile={maskFilePath}' if maskFilePath else ''

    return maskFileArgs


def setDefaultComments(selectedArms):
    """
    Generate default comments based on the selected arms, ensuring the order
    is 'b', then 'm' or 'r', and finally 'n'.

    Parameters
    ----------
    selectedArms : set
        Set of arms selected, which may include 'b', 'r', 'm', and 'n'.

    Returns
    -------
    str
        A string representing the default comment based on the selected arms.
    """
    # Define the priority order for arms
    armOrder = ['b', 'r', 'm', 'n']
    # Sort the selected arms according to the desired order
    orderedArms = ''.join([arm for arm in armOrder if arm in selectedArms])

    # Construct the comment
    return f"{orderedArms} arm"
