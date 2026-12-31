"""Read avatars through the Steam client already initialized by SteamworksPy."""

from ctypes import POINTER, byref, c_bool, c_int, c_uint8, c_uint32, c_uint64, c_void_p

from ._native_api import load_library


def _interface(lib, *accessors: str) -> int:
    # Windows ships Friends v017, Linux and macOS ship v018. Resolve the
    # pointer for this call only, since Steam may be shut down and restarted.
    for name in accessors:
        accessor = getattr(lib, name, None)
        if accessor is not None:
            accessor.argtypes = []
            accessor.restype = c_void_p
            handle = accessor()
            if handle:
                return handle
    raise RuntimeError(f"Steam interface unavailable: {accessors}")


def _friends(lib) -> int:
    return _interface(lib, "SteamAPI_SteamFriends_v018", "SteamAPI_SteamFriends_v017")


def request_avatar(steam_id: int) -> bool:
    """Request both name and avatar, returning True if Steam needs to fetch them."""
    lib = load_library()
    request = lib.SteamAPI_ISteamFriends_RequestUserInformation
    request.argtypes = [c_void_p, c_uint64, c_bool]
    request.restype = c_bool
    return request(_friends(lib), steam_id, False)


def read_medium_avatar(steam_id: int) -> bytes | None:
    """Return a 64×64 RGBA buffer once Steam has the user's medium avatar."""
    lib = load_library()
    get_avatar = lib.SteamAPI_ISteamFriends_GetMediumFriendAvatar
    get_avatar.argtypes = [c_void_p, c_uint64]
    get_avatar.restype = c_int
    image = get_avatar(_friends(lib), steam_id)
    if image <= 0:
        return None

    utils = _interface(lib, "SteamAPI_SteamUtils_v010")
    get_size = lib.SteamAPI_ISteamUtils_GetImageSize
    get_size.argtypes = [c_void_p, c_int, POINTER(c_uint32), POINTER(c_uint32)]
    get_size.restype = c_bool
    width, height = c_uint32(), c_uint32()
    if not get_size(utils, image, byref(width), byref(height)):
        return None
    if (width.value, height.value) != (64, 64):
        return None

    get_rgba = lib.SteamAPI_ISteamUtils_GetImageRGBA
    get_rgba.argtypes = [c_void_p, c_int, POINTER(c_uint8), c_int]
    get_rgba.restype = c_bool
    buffer = (c_uint8 * (width.value * height.value * 4))()
    if not get_rgba(utils, image, buffer, len(buffer)):
        return None
    return bytes(buffer)
