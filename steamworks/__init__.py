"""
Copyright (c) 2016 GP Garcia, CoaguCo Industries

Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated documentation files (the "Software"), to deal in the Software without restriction, including without limitation the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to permit persons to whom the Software is furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
"""
__version__ = '2.0.0'
__author__  = 'GP Garcia'

import sys, os, threading, time
from ctypes import *
from enum import Enum

from steamworks import util as steamworks_util
from steamworks.enums 		import *
from steamworks.structs 	import *
from steamworks.exceptions 	import *
from steamworks.methods 	import STEAMWORKS_METHODS


def _get_app_root():
    """Get the application root directory, consistent with config_manager.
    
    Handle PyInstaller packaging:
    - Single-file mode: use sys._MEIPASS (temporary extraction directory).
    - Directory mode: use the directory containing sys.executable.
    - Script execution: fix the project root using __file__, avoiding an IDE/external cwd
      that would load native/dynamic libraries or steam_appid.txt from the wrong location.
    """
    if getattr(sys, 'frozen', False):
        # Packaged execution.
        if hasattr(sys, '_MEIPASS'):
            # PyInstaller single-file mode: the DLL is in the root directory alongside _MEIPASS.
            # In single-file mode, however, the DLL should actually be in the extraction directory.
            return sys._MEIPASS
        else:
            # PyInstaller directory mode: the DLL belongs beside the executable.
            return os.path.dirname(sys.executable)
    else:
        # Script execution: fix the project root to avoid loading a native library from the wrong IDE/external cwd.
        return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _linux_dlopen_mode(*, global_symbols: bool = False, lazy: bool = False) -> int:
    """Build a Linux dlopen mode while staying portable to Python builds without flags."""
    mode = 0
    if global_symbols:
        mode |= getattr(os, "RTLD_GLOBAL", 0)
    else:
        mode |= getattr(os, "RTLD_LOCAL", 0)
    if lazy:
        mode |= getattr(os, "RTLD_LAZY", 0)
    else:
        mode |= getattr(os, "RTLD_NOW", 0)
    return mode


# SteamAPI_Init waits on the Steam client without a timeout of its own. While
# Windows boots, the client may be updating or still logging in and never
# answer, which used to hang every caller (launcher prelaunch import, main
# server startup, lazy reconnects) and with it the whole backend.
STEAM_INIT_TIMEOUT_SECONDS = 8.0
# Held by the worker for as long as the native call runs, possibly for good:
# the SDK is process-global, so a second call must not start meanwhile.
_native_init_guard = threading.Lock()


def _run_native_init(call, *, timeout: float | None = None, wait_for_pending: bool = False) -> int:
    """Run the native init on a daemon thread and stop waiting after ``timeout``.

    A native call cannot be interrupted, so a timed-out one is left behind.
    Until it returns, further attempts fail at once, because lazy reconnects may
    run on an event loop; afterwards the next attempt succeeds normally. With
    ``wait_for_pending``, the attempt spends its own timeout waiting for the
    abandoned call first.
    """
    if timeout is None:
        timeout = STEAM_INIT_TIMEOUT_SECONDS
    deadline = time.monotonic() + timeout
    if not (_native_init_guard.acquire(timeout=timeout) if wait_for_pending
            else _native_init_guard.acquire(blocking=False)):
        raise SteamConnectionException('A previous Steam initialization is still waiting for the Steam client')

    outcome: dict = {}

    def _worker() -> None:
        try:
            outcome['result'] = call()
        except BaseException as exc:
            outcome['error'] = exc
        finally:
            _native_init_guard.release()

    worker = threading.Thread(target=_worker, name='steam-native-init', daemon=True)
    try:
        worker.start()
    except BaseException:
        _native_init_guard.release()
        raise
    worker.join(max(0.0, deadline - time.monotonic()))
    if worker.is_alive():
        raise SteamConnectionException(f'Steam client did not respond within {timeout:g}s')
    if 'error' in outcome:
        raise outcome['error']
    return outcome['result']


def _registered_steam_process_is_stale() -> bool:
    """Whether the pid Steam left in the registry now belongs to an unrelated program.

    A Windows shutdown can end Steam before it clears its pid, and the number may
    be reused after the reboot. A wrong yes turns every Steam feature off, while a
    wrong no only costs the init timeout, so any name with "steam" in it (renamed
    or regional clients) and anything uncertain count as not stale.
    """
    if sys.platform != 'win32':
        return False
    try:
        import winreg

        import psutil

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Software\Valve\Steam\ActiveProcess') as key:
            pid = int(winreg.QueryValueEx(key, 'pid')[0])
        return pid > 0 and 'steam' not in psutil.Process(pid).name().lower()
    except Exception:
        return False


_LINUX_OPTIONAL_WRAPPER_METHODS = {
    "SteamShutdown",
    "SetInputActionManifestFilePath",
    "GetAnalogActionData",
    "GetConnectedControllers",
    "GetDigitalActionData",
    "GetAuthSessionTicket",
    "GetNumAchievements",
    "GetAchievementName",
    "GetAchievementDisplayAttribute",
    "Workshop_SetItemSubscribedCallback",
    "Workshop_SetItemUnsubscribedCallback",
    "Workshop_SuspendDownloads",
    "Workshop_SubscribeItem",
    "Workshop_UnsubscribeItem",
    "Workshop_CreateQueryUGCDetailsRequest",
    "Workshop_SetQueryCompletedCallback",
    "Workshop_SendQueryUGCRequest",
    "Workshop_GetQueryUGCResult",
    "MicroTxn_SetAuthorizationResponseCallback",
}

_LINUX_UNSAFE_WRAPPER_METHODS = {
    # Present in the bundled Linux wrapper, but segfaults with the current
    # libsteam_api.so used by source runs. Overlay diagnostics must not be able
    # to take down Steam initialization.
    "IsOverlayEnabled",
}


def _make_unavailable_steamworks_method(method_name: str):
    def _unavailable(*_args, **_kwargs):
        raise MissingSteamworksLibraryException(
            f'Linux Steamworks wrapper does not export "{method_name}". '
            "The bundled wrapper is older than the Linux Steamworks SDK library."
        )
    _unavailable._neko_steamworks_unavailable = True
    _unavailable._neko_steamworks_method_name = method_name
    return _unavailable


def _linux_get_symbol(cdll_handle, *names: str):
    for name in names:
        try:
            return getattr(cdll_handle, name)
        except AttributeError:
            continue
    raise AttributeError("none of the requested Steam API symbols is available: " + ", ".join(names))

from steamworks.interfaces.apps         import SteamApps
from steamworks.interfaces.friends      import SteamFriends
from steamworks.interfaces.matchmaking  import SteamMatchmaking
from steamworks.interfaces.music        import SteamMusic
from steamworks.interfaces.screenshots  import SteamScreenshots
from steamworks.interfaces.users        import SteamUsers
from steamworks.interfaces.userstats    import SteamUserStats
from steamworks.interfaces.utils        import SteamUtils
from steamworks.interfaces.workshop     import SteamWorkshop
from steamworks.interfaces.microtxn     import SteamMicroTxn
from steamworks.interfaces.input        import SteamInput

class STEAMWORKS(object):
    """
        Primary STEAMWORKS class used for fundamental handling of the STEAMWORKS API
    """
    _arch = Arch.x64  # Use 64-bit architecture directly to avoid import issues.
    _native_supported_platforms = ['linux', 'linux2', 'darwin', 'win32']

    def __init__(self, supported_platforms: list = []) -> None:
        self._supported_platforms = supported_platforms
        self._loaded 	= False
        self._cdll 		= None
        self._steam_api_cdll = None

        self.app_id 	= 0

        self._initialize()


    def _initialize(self) -> bool:
        """Initialize module by loading STEAMWORKS library

        :return: bool
        """
        platform = sys.platform
        if self._supported_platforms and platform not in self._supported_platforms:
            raise UnsupportedPlatformException(f'"{platform}" has been excluded')

        if platform not in STEAMWORKS._native_supported_platforms:
            raise UnsupportedPlatformException(f'"{platform}" is not being supported')

        # Get the application root directory, consistent with config_manager.
        app_root = _get_app_root()
        
        library_file_name = ''
        if platform in ['linux', 'linux2']:
            library_file_name = 'SteamworksPy.so'
            # Prefer loading from the application root.
            libsteam_path = os.path.join(app_root, 'libsteam_api.so')
            if os.path.isfile(libsteam_path):
                self._steam_api_cdll = CDLL(
                    libsteam_path,
                    mode=_linux_dlopen_mode(global_symbols=True, lazy=True),
                )
            elif os.path.isfile(os.path.join(os.path.dirname(__file__), 'libsteam_api.so')):
                self._steam_api_cdll = CDLL(
                    os.path.join(os.path.dirname(__file__), 'libsteam_api.so'),
                    mode=_linux_dlopen_mode(global_symbols=True, lazy=True),
                )
            else:
                raise MissingSteamworksLibraryException(f'Missing library "libsteam_api.so"')

        elif platform == 'darwin':
            library_file_name = 'SteamworksPy.dylib'

        elif platform == 'win32':
            library_file_name = 'SteamworksPy.dll' if STEAMWORKS._arch == Arch.x86 else 'SteamworksPy64.dll'

        else:
            # This case is theoretically unreachable
            raise UnsupportedPlatformException(f'"{platform}" is not being supported')

        # Search library files in priority order: application root > module directory.
        if os.path.isfile(os.path.join(app_root, library_file_name)):
            library_path = os.path.join(app_root, library_file_name)
        elif os.path.isfile(os.path.join(os.path.dirname(__file__), library_file_name)):
            library_path = os.path.join(os.path.dirname(__file__), library_file_name)
        else:
            raise MissingSteamworksLibraryException(f'Missing library {library_file_name}')

        # Look for steam_appid.txt in the application root.
        app_id_file = os.path.join(app_root, 'steam_appid.txt')
        if not os.path.isfile(app_id_file):
            raise FileNotFoundError(f'steam_appid.txt missing from {app_root}')

        with open(app_id_file, 'r', encoding='utf-8') as f:
            self.app_id	= int(f.read())

        try:
            if platform in ['linux', 'linux2']:
                # The bundled Linux SteamworksPy wrapper was built against the older
                # SteamAPI_Init symbol. Current Linux libsteam_api.so exposes
                # SteamAPI_InitSafe/Flat instead. Load the wrapper lazily so the
                # missing legacy init symbol does not prevent the rest of the
                # wrapper from binding to the still-present Steamworks symbols.
                self._cdll = CDLL(
                    library_path,
                    mode=_linux_dlopen_mode(global_symbols=True, lazy=True),
                )
            else:
                self._cdll = CDLL(library_path)  # Throw native exception in case of error
        except OSError as exc:
            if platform == 'darwin':
                dependency_path = os.path.join(os.path.dirname(library_path), 'libsteam_api.dylib')
                raise OSError(
                    f'{exc}. macOS may be blocking "{os.path.basename(library_path)}" via Gatekeeper. '
                    f'If you are launching from source, ensure the project root is the load root and try: '
                    f'xattr -dr com.apple.quarantine "{library_path}" "{dependency_path}" && '
                    f'codesign --force --sign - "{dependency_path}" && '
                    f'codesign --force --sign - "{library_path}"'
                ) from exc
            raise
        self._loaded 	= True

        self._load_steamworks_api()
        return self._loaded


    def _load_steamworks_api(self) -> None:
        """Load all methods from steamworks api and assign their correct arg/res types based on method map

        :return: None
        """
        if not self._loaded:
            raise SteamNotLoadedException('STEAMWORKS not yet loaded')

        for method_name, attributes in STEAMWORKS_METHODS.items():
            if sys.platform in ('linux', 'linux2') and method_name in _LINUX_UNSAFE_WRAPPER_METHODS:
                setattr(self, method_name, _make_unavailable_steamworks_method(method_name))
                continue
            try:
                f = getattr(self._cdll, method_name)
            except AttributeError:
                if sys.platform in ('linux', 'linux2') and method_name in _LINUX_OPTIONAL_WRAPPER_METHODS:
                    setattr(self, method_name, _make_unavailable_steamworks_method(method_name))
                    continue
                raise

            if 'restype' in attributes:
                f.restype = attributes['restype']

            if 'argtypes' in attributes:
                f.argtypes = attributes['argtypes']

            setattr(self, method_name, f)

        self._reload_steamworks_interfaces()


    def _reload_steamworks_interfaces(self) -> None:
        """Reload all interface classes

        :return: None
        """
        self.Apps           = SteamApps(self)
        self.Friends        = SteamFriends(self)
        self.Matchmaking    = SteamMatchmaking(self)
        self.Music          = SteamMusic(self)
        self.Screenshots    = SteamScreenshots(self)
        self.Users          = SteamUsers(self)
        self.UserStats      = SteamUserStats(self)
        self.Utils          = SteamUtils(self)
        self.Workshop       = SteamWorkshop(self)
        self.MicroTxn       = SteamMicroTxn(self)
        self.Input          = SteamInput(self)


    def initialize(self, *, wait_for_pending: bool = False) -> bool:
        """Initialize Steam API connection

        :param wait_for_pending: wait (within the init timeout) for an earlier
            attempt that is still running; never set this on an event loop
        :return: bool
        """
        if not self.loaded():
            raise SteamNotLoadedException('STEAMWORKS not yet loaded')

        if not self.IsSteamRunning():
            raise SteamNotRunningException('Steam is not running')

        if _registered_steam_process_is_stale():
            raise SteamNotRunningException('Steam is not running (stale process id)')

        # Boot up the Steam API
        if sys.platform in ('linux', 'linux2') and self._steam_api_cdll is not None:
            init_safe = _linux_get_symbol(
                self._steam_api_cdll,
                "SteamAPI_InitSafe",
                "SteamAPI_Init",
            )
            init_safe.restype = c_bool
            result = 0 if _run_native_init(init_safe, wait_for_pending=wait_for_pending) else 3
        else:
            result = _run_native_init(self._cdll.SteamInit, wait_for_pending=wait_for_pending)
        if result == 2:
            raise SteamNotRunningException('Steam is not running')

        elif result == 3:
            raise SteamConnectionException('Not logged on or connection to Steam client could not be established')

        elif result != 0:
            raise GenericSteamException('Failed to initialize STEAMWORKS API')

        return True

    def relaunch(self, app_id: int) -> bool:
        """

        :param app_id: int
        :return: None
        """
        return self._cdll.RestartAppIfNecessary()

    def unload(self) -> None:
        """Shuts down the Steamworks API, releases pointers and frees memory.

        :return: None
        """
        if sys.platform in ('linux', 'linux2') and self._steam_api_cdll is not None:
            shutdown = _linux_get_symbol(self._steam_api_cdll, "SteamAPI_Shutdown")
            shutdown()
        else:
            self._cdll.SteamShutdown()
        self._loaded    = False
        self._cdll      = None


    def loaded(self) -> bool:
        """Is library loaded and everything populated

        :return: bool
        """
        return (self._loaded and self._cdll)


    def run_callbacks(self) -> bool:
        """Execute all callbacks

        :return: bool
        """
        if not self.loaded():
            raise SteamNotLoadedException('STEAMWORKS not yet loaded')

        self._cdll.RunCallbacks()
        return True

    def run_forever(self, base_interval: float = 1.0) -> None:
        """Loop and call Steam.run_callbacks in specified interval

        :param base_interval: float
        :return: None
        """
        while True:
            self.run_callbacks()
            time.sleep(base_interval)
