#!/usr/bin/python3
"""User-level SteamVR Room Setup launcher and read-only Chaperone status (PBR Quest 2).

This module does not start or stop SteamVR, games or services, does not write files or settings, and never touches
raw controller/headset devices.  It only talks to an already-running SteamVR through its ARM64 OpenVR client library:

- Reads the shipped ``<vr>/tools/tools.vrmanifest`` entry ``openvr.tool.steamvr_room_setup`` and validates the
  Linux ARM64 launch path and its AArch64 binary/script.  If SteamVR only ships the x86_64 ``binary_path_linux``
  path, or no usable ARM64 tool exists, status/launch fail closed with concrete blockers.
- Uses OpenVR ``IVRApplications_007`` (LaunchApplication index 6, scene state index 25, scene pid index 29;
  from Valve's openvr_capi.h / openvr.h) and ``IVRChaperone_004`` (GetCalibrationState, GetPlayAreaSize,
  GetPlayAreaRect, AreBoundsVisible) plus ``IVRSystem_026/023`` only to detect a driver-provided chaperone.
- Launches only with ``IVRApplications::LaunchApplication('openvr.tool.steamvr_room_setup')``.  Valve documents
  that call as: "The existing scene application will exit and then the new application will start."  Refuses to
  launch while a scene application is active so Room Setup cannot close a running game.  Never calls
  PerformApplicationPrelaunchCheck (its documentation says that call itself causes the current scene application
  to quit) or any Chaperone/ChaperoneSetup mutator.
- Reports a driver-provided chaperone JSON/path as unverified rather than automatically real or fake: status fails
  closed (``calibrated`` is False) with a ``driver_provided_chaperone`` blocker.  Play-area dimensions alone,
  including an exact 2 x 2 m origin-centred square, do not prove provenance.  Chaperone status is informational only
  and is not a claim of physical safety.
"""
import ctypes as C
import json
import math
import os
import platform
import struct
import sys
from pathlib import Path

APP_KEY = 'openvr.tool.steamvr_room_setup'
APP_NAME = 'SteamVR Room Setup'
DEFAULT_VR_ROOT = Path('/opt/steamvr')
MANIFEST_REL = Path('tools/tools.vrmanifest')
OPENVR_LIB_REL = Path('bin/linuxarm64/libopenvr_api.so')
STEAMVR_MARKERS = (Path('/tmp/q2vr/pid'), Path('/dev/shm/q2vr.active'))

SAFETY_NOTICE = (
    'Read-only SteamVR Chaperone status only: it does not prove that the real room is safe, that the '
    'boundary matches physical walls, or that Chaperone is visible. Always check your playspace.'
)
LAUNCH_CLOSES_GAME_NOTE = (
    'SteamVR LaunchApplication exits the current scene application before starting the new application; '
    'launching Room Setup during gameplay can close the game. This helper refuses while a scene app is active.'
)

# ChaperoneCalibrationState (Valve openvr_capi.h / openvr.h).
CALIBRATION_NAMES = {
    1: 'ChaperoneCalibrationState_OK',
    100: 'ChaperoneCalibrationState_Warning',
    101: 'ChaperoneCalibrationState_Warning_BaseStationMayHaveMoved',
    102: 'ChaperoneCalibrationState_Warning_BaseStationRemoved',
    103: 'ChaperoneCalibrationState_Warning_SeatedBoundsInvalid',
    200: 'ChaperoneCalibrationState_Error',
    201: 'ChaperoneCalibrationState_Error_BaseStationUninitialized',
    202: 'ChaperoneCalibrationState_Error_BaseStationConflict',
    203: 'ChaperoneCalibrationState_Error_PlayAreaInvalid',
    204: 'ChaperoneCalibrationState_Error_CollisionBoundsInvalid',
}

# EVRSceneApplicationState (Valve openvr.h).
SCENE_STATE_NAMES = {
    0: 'EVRSceneApplicationState_None',
    1: 'EVRSceneApplicationState_Starting',
    2: 'EVRSceneApplicationState_Quitting',
    3: 'EVRSceneApplicationState_Running',
    4: 'EVRSceneApplicationState_Waiting',
}

# EVRApplicationError (Valve openvr.h) for readable CLI/UI errors.
APP_ERROR_NAMES = {
    0: 'VRApplicationError_None',
    100: 'VRApplicationError_AppKeyAlreadyExists',
    101: 'VRApplicationError_NoManifest',
    102: 'VRApplicationError_NoApplication',
    103: 'VRApplicationError_InvalidIndex',
    104: 'VRApplicationError_UnknownApplication',
    105: 'VRApplicationError_IPCFailed',
    106: 'VRApplicationError_ApplicationAlreadyRunning',
    107: 'VRApplicationError_InvalidManifest',
    108: 'VRApplicationError_InvalidApplication',
    109: 'VRApplicationError_LaunchFailed',
    110: 'VRApplicationError_ApplicationAlreadyStarting',
    111: 'VRApplicationError_LaunchInProgress',
    112: 'VRApplicationError_OldApplicationQuitting',
    113: 'VRApplicationError_TransitionAborted',
    114: 'VRApplicationError_IsTemplate',
    115: 'VRApplicationError_SteamVRIsExiting',
    116: 'VRApplicationError_WaitingForChaperone',
    200: 'VRApplicationError_BufferTooSmall',
    201: 'VRApplicationError_PropertyNotSet',
    202: 'VRApplicationError_UnknownProperty',
    203: 'VRApplicationError_InvalidParameter',
    300: 'VRApplicationError_NotImplemented',
}

# ETrackedDeviceProperty (Valve openvr.h): HMD driver-provided chaperone properties (unverified provenance).
PROP_DRIVER_CHAPERONE_PATH = 2048
PROP_DRIVER_CHAPERONE_JSON = 2095

# ETrackedPropertyError (Valve openvr.h).
TRACKED_PROP_SUCCESS = 0
TRACKED_PROP_BUFFER_TOO_SMALL = 3
TRACKED_PROP_UNKNOWN_PROPERTY = 4
TRACKED_PROP_VALUE_NOT_PROVIDED = 7

EM_AARCH64 = 183
EM_386 = 3
EM_X86_64 = 62

VR_APPLICATION_BACKGROUND = 3          # Valve openvr.h: does not start SteamVR if it is not already running.
VR_APPLICATION_ERROR_NONE = 0


def _blocker(code, detail):
    return {'code': code, 'detail': detail}


def _add(target, code, detail):
    item = _blocker(code, detail)
    if item not in target:
        target.append(item)
    return item


def _detect_platform():
    if not sys.platform.startswith('linux'):
        return '%s-%s' % (sys.platform, platform.machine() or 'unknown')
    machine = (platform.machine() or '').lower()
    if machine in ('aarch64', 'arm64'):
        return 'linux-arm64'
    return 'linux-' + (machine or 'unknown')


def _is_linux_arm64(platform_name):
    return platform_name == 'linux-arm64'


def _steamvr_running():
    return any(path.exists() for path in STEAMVR_MARKERS)


def _elf_machine(head):
    """ELF64 little-endian machine number, or None if head is not such an ELF header."""
    if len(head) < 20 or head[:4] != b'\x7fELF' or head[4] != 2 or head[5] != 1:
        return None
    return struct.unpack_from('<H', head, 18)[0]


def _read_head(path, count=20):
    try:
        with path.open('rb') as stream:
            return stream.read(count)
    except OSError:
        return b''


def _check_arm_elf(path):
    head = _read_head(path)
    if len(head) < 20 or head[:4] != b'\x7fELF':
        return False, 'is not an ELF file'
    if head[4] != 2 or head[5] != 1:
        return False, 'is not a 64-bit little-endian ELF'
    machine = _elf_machine(head)
    if machine != EM_AARCH64:
        return False, 'ELF machine %s is not AArch64 (%d)' % (machine, EM_AARCH64)
    return True, 'AArch64 ELF'


def _is_executable(path):
    return path.is_file() and os.access(path, os.X_OK)


def _check_arm_tool(path):
    """Validate the manifest launcher, including shell wrappers next to their ARM64 payload."""
    head = _read_head(path)
    if head[:4] == b'\x7fELF':
        return _check_arm_elf(path)
    if head[:2] != b'#!':
        return False, 'tool is neither an ELF executable nor a shell launcher'
    # A launcher script is fine only when its tool directory contains an AArch64 ELF and no x86 ELF.
    found_arm = False
    other = []
    seen = 0
    try:
        for root, dirs, files in os.walk(path.parent):
            dirs.sort()
            for name in sorted(files):
                candidate = Path(root) / name
                seen += 1
                if seen > 1000:
                    break
                file_head = _read_head(candidate)
                if file_head[:4] != b'\x7fELF':
                    continue
                machine = _elf_machine(file_head)
                if machine == EM_AARCH64:
                    found_arm = True
                elif machine in (EM_X86_64, EM_386):
                    other.append(str(candidate.relative_to(path.parent)))
            if seen > 1000 or other:
                break
    except OSError as error:
        return False, 'cannot inspect tool directory: %s' % error
    if other:
        return False, 'tool directory contains non-AArch64 ELF: %s' % ', '.join(other[:3])
    if not found_arm:
        return False, 'shell launcher has no AArch64 ELF payload in its tool directory'
    return True, 'shell launcher with AArch64 payload'


def _load_manifest(vr_root, setup_blockers):
    path = vr_root / MANIFEST_REL
    try:
        data = json.loads(path.read_text(encoding='utf-8-sig'))
    except FileNotFoundError:
        _add(setup_blockers, 'room_setup_manifest_missing',
             'SteamVR tools manifest not found at %s' % path)
        return None, None
    except (OSError, UnicodeError, ValueError) as error:
        _add(setup_blockers, 'room_setup_manifest_invalid',
             'Cannot read SteamVR tools manifest %s: %s' % (path, error))
        return None, None
    apps = data.get('applications') if isinstance(data, dict) else None
    if not isinstance(apps, list):
        _add(setup_blockers, 'room_setup_manifest_invalid',
             'SteamVR tools manifest %s has no applications list' % path)
        return None, None
    matches = [a for a in apps if isinstance(a, dict) and a.get('app_key') == APP_KEY]
    if not matches:
        _add(setup_blockers, 'room_setup_not_declared',
             'SteamVR tools manifest %s does not declare %s' % (path, APP_KEY))
        return None, None
    if len(matches) > 1:
        _add(setup_blockers, 'room_setup_declared_multiple_times',
             'SteamVR tools manifest %s declares %s more than once' % (path, APP_KEY))
        return None, None
    return matches[0], path


def _resolve_room_setup(vr_root, setup_blockers):
    """Inspect the shipped manifest and fail closed unless a valid Linux ARM64 setup tool is present."""
    entry, manifest_path = _load_manifest(vr_root, setup_blockers)
    if entry is None:
        return None
    launch_type = entry.get('launch_type')
    if launch_type != 'binary':
        _add(setup_blockers, 'room_setup_not_binary',
             '%s manifest launch_type is %r, expected "binary"' % (APP_KEY, launch_type))
        return None
    arm_rel = entry.get('binary_path_linux_arm')
    if not isinstance(arm_rel, str) or not arm_rel.strip():
        detail = ('%s manifest has no binary_path_linux_arm for Linux ARM64' % APP_KEY)
        if 'binary_path_linux' in entry:
            detail += ('; it only declares binary_path_linux=%r (x86_64 launcher)' % entry.get('binary_path_linux'))
        _add(setup_blockers, 'room_setup_arm_path_missing', detail)
        return None
    manifest_dir = manifest_path.parent
    raw = Path(arm_rel)
    try:
        candidate = (manifest_dir / raw).resolve(strict=True) if not raw.is_absolute() else raw.resolve(strict=True)
    except (OSError, RuntimeError):
        _add(setup_blockers, 'room_setup_tool_missing',
             'ARM64 Room Setup path %r from %s does not exist' % (arm_rel, manifest_path))
        return None
    try:
        root_resolved = vr_root.resolve(strict=True)
    except OSError:
        root_resolved = vr_root
    if candidate != root_resolved and root_resolved not in candidate.parents:
        _add(setup_blockers, 'room_setup_tool_outside_steamvr',
             'ARM64 Room Setup path %r escapes SteamVR root %s' % (arm_rel, root_resolved))
        return None
    if not candidate.is_file():
        _add(setup_blockers, 'room_setup_tool_missing',
             'ARM64 Room Setup path %r is not a file' % arm_rel)
        return None
    if not _is_executable(candidate):
        _add(setup_blockers, 'room_setup_tool_not_executable',
             'ARM64 Room Setup tool %s is not executable' % candidate)
        return None
    ok, detail = _check_arm_tool(candidate)
    if not ok:
        _add(setup_blockers, 'room_setup_tool_unsupported_abi',
             'ARM64 Room Setup tool %s cannot be verified: %s' % (candidate, detail))
        return None
    arguments = entry.get('arguments')
    if not isinstance(arguments, str):
        arguments = ''
    try:
        rel = candidate.relative_to(root_resolved).as_posix()
    except ValueError:
        rel = candidate.as_posix()
    return {
        'manifest': str(manifest_path),
        'tool_path': str(candidate),
        'tool_rel': rel,
        'arguments': arguments,
        'abi': detail,
    }


def _resolve_openvr_lib(vr_root, status_blockers, launch_blockers):
    path = vr_root / OPENVR_LIB_REL
    try:
        resolved = path.resolve(strict=True)
    except (OSError, RuntimeError):
        detail = 'ARM64 OpenVR client library missing at %s' % path
        _add(status_blockers, 'openvr_runtime_missing', detail)
        _add(launch_blockers, 'openvr_runtime_missing', detail)
        return None
    if not resolved.is_file():
        detail = 'ARM64 OpenVR client library path is not a file: %s' % resolved
        _add(status_blockers, 'openvr_runtime_missing', detail)
        _add(launch_blockers, 'openvr_runtime_missing', detail)
        return None
    ok, detail = _check_arm_elf(resolved)
    if not ok:
        text = 'OpenVR client library %s is unsupported: %s' % (resolved, detail)
        _add(status_blockers, 'openvr_runtime_unsupported_abi', text)
        _add(launch_blockers, 'openvr_runtime_unsupported_abi', text)
        return None
    return resolved


class OpenVRError(RuntimeError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


class HmdVector3(C.Structure):
    _fields_ = [('v', C.c_float * 3)]


class HmdQuad(C.Structure):
    _fields_ = [('vCorners', HmdVector3 * 4)]


class _OpenVRSession:
    """Minimal OpenVR client using only the interfaces and slots declared in Valve's headers."""

    def __init__(self, lib_path):
        try:
            self.lib = C.CDLL(str(lib_path))
            self.lib.VR_InitInternal2.restype = C.c_uint32
            self.lib.VR_InitInternal2.argtypes = [C.POINTER(C.c_int), C.c_int, C.c_char_p]
            self.lib.VR_GetGenericInterface.restype = C.c_void_p
            self.lib.VR_GetGenericInterface.argtypes = [C.c_char_p, C.POINTER(C.c_int)]
            self.lib.VR_ShutdownInternal.restype = None
        except (OSError, AttributeError) as error:
            raise OpenVRError(None, 'cannot load OpenVR client %s: %s' % (lib_path, error))
        err = C.c_int(0)
        try:
            self.lib.VR_InitInternal2(C.byref(err), VR_APPLICATION_BACKGROUND, None)
        except OSError as error:
            raise OpenVRError(None, 'OpenVR init call failed: %s' % error)
        if err.value:
            raise OpenVRError(err.value, 'OpenVR VR_InitInternal2 failed with error %d' % err.value)
        self._closed = False
        self._tables = []
        apps = self._table(b'FnTable:IVRApplications_007')
        chaperone = self._table(b'FnTable:IVRChaperone_004')
        system_name = None
        get_string = None
        for name, slot in ((b'FnTable:IVRSystem_026', 28), (b'FnTable:IVRSystem_023', 27)):
            table = self._table(name)
            if table is not None:
                system_name = name
                get_string = self._bind(table, slot, C.c_uint32, C.c_uint32, C.c_int, C.c_char_p,
                                        C.c_uint32, C.POINTER(C.c_int))
                break

        # IVRApplications_007 table indices from Valve openvr_capi.h v2.12.14.
        self._is_installed = self._bind(apps, 2, C.c_bool, C.c_char_p)
        self._launch = self._bind(apps, 6, C.c_int, C.c_char_p)
        self._get_app_pid = self._bind(apps, 12, C.c_uint32, C.c_char_p)
        self._get_scene_state = self._bind(apps, 25, C.c_int)
        self._get_scene_pid = self._bind(apps, 29, C.c_uint32)
        # IVRChaperone_004 table indices from Valve openvr_capi.h. Read-only slots only.
        self._get_cal_state = self._bind(chaperone, 0, C.c_int)
        self._get_size = self._bind(chaperone, 1, C.c_bool, C.POINTER(C.c_float), C.POINTER(C.c_float))
        self._get_rect = self._bind(chaperone, 2, C.c_bool, C.POINTER(HmdQuad))
        self._get_bounds_visible = self._bind(chaperone, 6, C.c_bool)
        # IVRSystem_026 slot 28 / IVRSystem_023 slot 27: GetStringTrackedDeviceProperty.
        self._get_string_property = get_string
        self._system_version = system_name.decode('ascii') if system_name else None

    def _table(self, name):
        err = C.c_int(0)
        address = self.lib.VR_GetGenericInterface(name, C.byref(err))
        if not address or err.value:
            return None
        table = C.cast(address, C.POINTER(C.c_void_p))
        self._tables.append(table)
        return table

    @staticmethod
    def _bind(table, index, result, *arguments):
        if table is None:
            return None
        return C.CFUNCTYPE(result, *arguments)(table[index])

    def close(self):
        if not self._closed:
            self._closed = True
            try:
                self.lib.VR_ShutdownInternal()
            except OSError:
                pass

    def is_application_installed(self, app_key):
        if self._is_installed is None:
            return None
        return bool(self._is_installed(app_key.encode('ascii')))

    def get_application_process_id(self, app_key):
        if self._get_app_pid is None:
            return None
        return int(self._get_app_pid(app_key.encode('ascii')))

    def launch_application(self, app_key):
        if self._launch is None:
            return None
        return int(self._launch(app_key.encode('ascii')))

    def get_scene_state(self):
        if self._get_scene_state is None:
            return None
        return int(self._get_scene_state())

    def get_current_scene_process_id(self):
        if self._get_scene_pid is None:
            return None
        return int(self._get_scene_pid())

    def chaperone_state(self):
        if self._get_cal_state is None:
            return None
        return int(self._get_cal_state())

    def play_area_size(self):
        if self._get_size is None:
            return None
        x, z = C.c_float(0.0), C.c_float(0.0)
        if not self._get_size(C.byref(x), C.byref(z)):
            return None
        return float(x.value), float(z.value)

    def play_area_rect(self):
        if self._get_rect is None:
            return None
        quad = HmdQuad()
        if not self._get_rect(C.byref(quad)):
            return None
        return [[float(corner.v[i]) for i in range(3)] for corner in quad.vCorners]

    def bounds_visible(self):
        if self._get_bounds_visible is None:
            return None
        return bool(self._get_bounds_visible())

    def _string_property_status(self, prop):
        if self._get_string_property is None:
            return 'unknown'
        buf = C.create_string_buffer(8192)
        err = C.c_int(0)
        length = self._get_string_property(0, prop, buf, len(buf), C.byref(err))
        code = int(err.value)
        if code == TRACKED_PROP_SUCCESS:
            return 'present' if buf.value else 'absent'
        if code == TRACKED_PROP_BUFFER_TOO_SMALL:
            return 'present' if length > 1 or buf.value else 'absent'
        if code in (TRACKED_PROP_UNKNOWN_PROPERTY, TRACKED_PROP_VALUE_NOT_PROVIDED):
            return 'absent'
        if code in (8, 10):  # StringExceedsMaximumLength, PermissionDenied: provided but unusable for our check.
            return 'present' if code == 8 else 'unknown'
        return 'unknown'

    def driver_provided_chaperone(self):
        """True: driver-provided chaperone JSON/path reported; False: neither; None: cannot determine."""
        if self._get_string_property is None:
            return None
        unknown = False
        for prop in (PROP_DRIVER_CHAPERONE_JSON, PROP_DRIVER_CHAPERONE_PATH):
            value = self._string_property_status(prop)
            if value == 'present':
                return True
            if value == 'unknown':
                unknown = True
        return None if unknown else False


def _finite_positive(value):
    return isinstance(value, (int, float)) and math.isfinite(value) and value > 0.0


def _valid_play_area(size, rect):
    if not isinstance(size, (tuple, list)) or len(size) != 2:
        return False
    if not _finite_positive(float(size[0])) or not _finite_positive(float(size[1])):
        return False
    if not isinstance(rect, (list, tuple)) or len(rect) != 4:
        return False
    for corner in rect:
        if not isinstance(corner, (list, tuple)) or len(corner) != 3:
            return False
        if not all(isinstance(v, (int, float)) and math.isfinite(v) for v in corner):
            return False
    return True


def _result(vr_root):
    return {
        'supported': False,
        'calibrated': False,
        'calibration_state': None,
        'calibration_state_name': None,
        'play_area': None,
        'play_area_rect': None,
        'bounds_visible': None,
        'setup_app_key': APP_KEY,
        'setup_app_name': APP_NAME,
        'setup_tool': None,
        'setup_arguments': None,
        'setup_available': False,
        'launch_available': False,
        'scene_active': None,
        'scene_state': None,
        'scene_state_name': None,
        'scene_process_id': None,
        'setup_process_id': None,
        'vr_root': str(vr_root),
        'blockers': [],
        'setup_blockers': [],
        'launch_blockers': [],
        'warnings': [],
        'safety_notice': SAFETY_NOTICE,
        'launch_closes_game': True,
        'launch_closes_game_note': LAUNCH_CLOSES_GAME_NOTE,
    }


def _inspect(vr_root, platform_name, steamvr_running, openvr_factory):
    vr_root = Path(vr_root)
    plat = _detect_platform() if platform_name is None else str(platform_name)
    supported = _is_linux_arm64(plat)
    result = _result(vr_root)
    result['supported'] = supported
    status_blockers = result['blockers']
    setup_blockers = result['setup_blockers']
    launch_blockers = result['launch_blockers']
    session = None

    def finish(active_session=None):
        result['setup_available'] = supported and not setup_blockers
        result['launch_available'] = supported and not launch_blockers
        result['calibrated'] = supported and not status_blockers
        return result, active_session

    if not supported:
        detail = ('Unsupported runtime platform %r; Room Setup helper supports only Linux ARM64 (Quest 2) '
                  'and refuses x86/other runtimes or ABIs' % plat)
        _add(status_blockers, 'unsupported_platform', detail)
        _add(setup_blockers, 'unsupported_platform', detail)
        _add(launch_blockers, 'unsupported_platform', detail)
        return finish(None)

    setup = _resolve_room_setup(vr_root, setup_blockers)
    for item in setup_blockers:
        _add(launch_blockers, item['code'], item['detail'])
    if setup is not None:
        result['setup_tool'] = setup['tool_rel']
        result['setup_arguments'] = setup['arguments']

    running = _steamvr_running() if steamvr_running is None else bool(steamvr_running)
    if not running:
        detail = ('SteamVR is not running (no %s); this helper will not start SteamVR, services or games'
                  % ' or '.join(str(p) for p in STEAMVR_MARKERS))
        _add(status_blockers, 'steamvr_not_running', detail)
        _add(launch_blockers, 'steamvr_not_running', detail)
        return finish(None)

    lib_path = _resolve_openvr_lib(vr_root, status_blockers, launch_blockers)
    if lib_path is None:
        return finish(None)

    factory = _OpenVRSession if openvr_factory is None else openvr_factory
    try:
        session = factory(lib_path)
    except OpenVRError as error:
        detail = 'OpenVR session failed: %s' % error
        _add(status_blockers, 'openvr_init_failed', detail)
        _add(launch_blockers, 'openvr_init_failed', detail)
        return finish(None)
    except OSError as error:
        detail = 'Cannot connect to running SteamVR: %s' % error
        _add(status_blockers, 'openvr_init_failed', detail)
        _add(launch_blockers, 'openvr_init_failed', detail)
        return finish(None)

    # Runtime application registration and launch safety.
    installed = session.is_application_installed(APP_KEY)
    if installed is None:
        detail = 'SteamVR IVRApplications_007 interface is unavailable; cannot verify Room Setup registration'
        _add(setup_blockers, 'applications_interface_unavailable', detail)
        _add(launch_blockers, 'applications_interface_unavailable', detail)
    elif not installed:
        detail = 'SteamVR reports %s is not installed/registered (missing or rejected tools.vrmanifest)' % APP_KEY
        _add(setup_blockers, 'room_setup_not_registered', detail)
        _add(launch_blockers, 'room_setup_not_registered', detail)

    setup_pid = None
    if installed:
        setup_pid = session.get_application_process_id(APP_KEY)
    if setup_pid:
        result['setup_process_id'] = int(setup_pid)
        _add(launch_blockers, 'room_setup_already_running',
             'SteamVR reports Room Setup is already running (process %d)' % int(setup_pid))

    if installed is not None:
        state = session.get_scene_state()
        scene_pid = session.get_current_scene_process_id()
        if state is None or scene_pid is None:
            _add(launch_blockers, 'scene_state_unavailable',
                 'Cannot confirm that no scene application is running; refusing to launch Room Setup')
        else:
            state = int(state)
            scene_pid = int(scene_pid)
            result['scene_state'] = state
            result['scene_state_name'] = SCENE_STATE_NAMES.get(state, 'Unknown(%d)' % state)
            result['scene_process_id'] = scene_pid
            active = state != 0 or scene_pid != 0
            result['scene_active'] = active
            if active:
                detail = ('SteamVR reports scene application state %s (%d), process %d; LaunchApplication would '
                          'exit it first and could close the game. Close the game before starting Room Setup.'
                          % (result['scene_state_name'], state, scene_pid))
                _add(launch_blockers, 'scene_application_active', detail)

    # Read-only Chaperone status.
    calibration_state = session.chaperone_state()
    if calibration_state is None:
        _add(status_blockers, 'chaperone_interface_unavailable',
             'SteamVR IVRChaperone_004 interface is unavailable; cannot read Chaperone status')
    else:
        calibration_state = int(calibration_state)
        result['calibration_state'] = calibration_state
        result['calibration_state_name'] = CALIBRATION_NAMES.get(
            calibration_state, 'UnknownChaperoneState(%d)' % calibration_state)
        bounds = session.bounds_visible()
        result['bounds_visible'] = None if bounds is None else bool(bounds)
        if calibration_state != 1:
            code = 'calibration_warning' if 100 <= calibration_state < 200 else 'calibration_missing'
            _add(status_blockers, code,
                 'Chaperone calibration is not OK: %s (%d); no real room calibration is accepted'
                 % (result['calibration_state_name'], calibration_state))
        else:
            size = session.play_area_size()
            rect = session.play_area_rect()
            if not _valid_play_area(size, rect):
                _add(status_blockers, 'play_area_invalid',
                     'Chaperone reports OK but play area size/rect is missing, non-finite or non-positive')
            else:
                result['play_area'] = {'x': float(size[0]), 'z': float(size[1])}
                result['play_area_rect'] = [[float(v) for v in corner] for corner in rect]
                provided = session.driver_provided_chaperone()
                if provided is None:
                    _add(status_blockers, 'chaperone_provenance_unavailable',
                         'Cannot verify whether Chaperone came from an HMD driver property; refusing to call it real')
                elif provided:
                    _add(status_blockers, 'driver_provided_chaperone',
                         'HMD reports a driver-provided Chaperone JSON/path (OpenVR props 2095/2048); '
                         'driver-supplied boundaries are unverified by this read-only helper and not accepted '
                         'as confirmed Room Setup calibration')

    return finish(session)


def _close_session(session):
    if session is not None:
        try:
            session.close()
        except Exception:
            pass


def get_status(vr_root=None, platform_name=None, steamvr_running=None, openvr_factory=None):
    """Read-only status dict for UI/CLI; never launches or changes anything."""
    root = DEFAULT_VR_ROOT if vr_root is None else Path(vr_root)
    result, session = _inspect(root, platform_name, steamvr_running, openvr_factory)
    _close_session(session)
    return result


def launch_room_setup(vr_root=None, platform_name=None, steamvr_running=None, openvr_factory=None):
    """Ask running SteamVR to launch its registered Room Setup tool, refusing if it would exit a scene app."""
    root = DEFAULT_VR_ROOT if vr_root is None else Path(vr_root)
    result, session = _inspect(root, platform_name, steamvr_running, openvr_factory)
    out = {
        'ok': False,
        'launched': False,
        'app_key': APP_KEY,
        'error_code': None,
        'error_name': None,
        'blockers': [],
        'warnings': [],
        'safety_notice': SAFETY_NOTICE,
        'launch_closes_game': True,
        'launch_closes_game_note': LAUNCH_CLOSES_GAME_NOTE,
    }
    try:
        if not result['launch_available'] or session is None:
            out['blockers'] = list(result['launch_blockers'])
            return out
        error = session.launch_application(APP_KEY)
        if error is None:
            _add(out['blockers'], 'launch_interface_unavailable',
                 'SteamVR IVRApplications_007 LaunchApplication is unavailable')
            return out
        error = int(error)
        if error == VR_APPLICATION_ERROR_NONE:
            out['ok'] = True
            out['launched'] = True
            out['warnings'].append(
                'SteamVR accepted the LaunchApplication(%s) request; this helper cannot verify that the Room Setup '
                'window opened or that calibration was saved.' % APP_KEY)
            return out
        name = APP_ERROR_NAMES.get(error, 'UnknownApplicationError(%d)' % error)
        out['error_code'] = error
        out['error_name'] = name
        _add(out['blockers'], 'steamvr_rejected_launch',
             'SteamVR LaunchApplication(%s) returned %d (%s)' % (APP_KEY, error, name))
        return out
    except (OpenVRError, OSError) as error:
        _add(out['blockers'], 'openvr_launch_error', 'OpenVR launch failed: %s' % error)
        return out
    finally:
        _close_session(session)


def integration_contract():
    """Small machine-readable summary for both UI callers (Quest panel and Steam/desktop interface)."""
    return {
        'module': 'room_setup.py',
        'status_call': 'room_setup.get_status()',
        'launch_call': 'room_setup.launch_room_setup()',
        'setup_app_key': APP_KEY,
        'setup_app_name': APP_NAME,
        'read_only_status': True,
        'launch_closes_game': True,
        'launch_closes_game_note': LAUNCH_CLOSES_GAME_NOTE,
        'safety_notice': SAFETY_NOTICE,
        'blocker_codes': [
            'unsupported_platform', 'room_setup_manifest_missing', 'room_setup_manifest_invalid',
            'room_setup_not_declared', 'room_setup_not_binary', 'room_setup_arm_path_missing',
            'room_setup_tool_missing', 'room_setup_tool_outside_steamvr', 'room_setup_tool_not_executable',
            'room_setup_tool_unsupported_abi', 'openvr_runtime_missing', 'openvr_runtime_unsupported_abi',
            'steamvr_not_running', 'openvr_init_failed', 'applications_interface_unavailable',
            'room_setup_not_registered', 'room_setup_already_running', 'scene_state_unavailable',
            'scene_application_active', 'chaperone_interface_unavailable', 'calibration_warning',
            'calibration_missing', 'play_area_invalid', 'chaperone_provenance_unavailable',
            'driver_provided_chaperone', 'placeholder_play_area', 'launch_interface_unavailable',
            'steamvr_rejected_launch', 'openvr_launch_error',
        ],
    }


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 1 or args[0] not in ('status', 'launch', 'contract'):
        print('usage: room_setup.py status|launch|contract', file=sys.stderr)
        return 2
    if args[0] == 'status':
        result = get_status()
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0
    if args[0] == 'launch':
        result = launch_room_setup()
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0 if result['ok'] else 1
    print(json.dumps(integration_contract(), indent=2, sort_keys=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
