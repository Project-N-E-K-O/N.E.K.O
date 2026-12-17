"""Reconcile role-level user-profile consent separately from static settings and memory."""
from services.chat_sync.recent_protocol import canonical

from memory.user_profile import character_profile_sharing_preference
from utils.asyncio_retirement import await_retirement
from utils.character_memory import character_config_mutation_lock
from utils.config_manager.reserved_schema import get_character_uid, get_reserved, set_reserved


def stage_first_read(characters, uid, owner, active):
    """Close the local profile gate before making a new binding visible."""
    for role in characters['猫娘'].values():
        if not isinstance(role, dict) or get_character_uid(role) != uid:
            continue
        previous = get_reserved(role, 'profile_sharing_receipt')
        same = isinstance(previous, dict) and previous.get('owner') == owner and previous.get('uid') == uid
        if active and same and type(previous.get('enabled')) is bool:
            return False
        waiting = {**(previous if same else {}), 'awaitingFirstRead': True}
        if previous == waiting:
            return False
        set_reserved(role, 'profile_sharing_receipt', waiting)
        return True
    return False


def bound_profile_role(characters, uid):
    for role in characters['猫娘'].values():
        if isinstance(role, dict) and get_character_uid(role) == uid:
            return role
    raise ValueError('chat_sync_retry_later')


async def sync_profile_sharing(config, binding, request, commit):
    uid, owner = binding['character_uid'], binding['owner_id']
    path = f'/v1/chat-sync/characters/{uid}/profile-sharing'

    def snapshot(role):
        receipt = get_reserved(role, 'profile_sharing_receipt')
        return character_profile_sharing_preference(role), receipt

    def checked(head):
        if (not isinstance(head, dict) or head.get('ownerId') != owner or head.get('characterSyncId') != uid
                or type(head.get('revision')) is not int or not 0 <= head['revision'] <= 2**53 - 1
                or type(head.get('enabled')) is not bool):
            raise ValueError('invalid_profile_sharing_receipt')
        return head

    original = snapshot(bound_profile_role(await config.aload_characters(), uid))
    desired, receipt = original
    known = (isinstance(receipt, dict) and receipt.get('owner') == owner and receipt.get('uid') == uid
             and type(receipt.get('revision')) is int and 0 <= receipt['revision'] <= 2**53 - 1
             and type(receipt.get('enabled')) is bool)
    head = checked(await request('GET', path, None))
    if known and head['revision'] < receipt['revision']:
        return
    same_domain = isinstance(receipt, dict) and receipt.get('owner') == owner and receipt.get('uid') == uid
    pending = receipt.get('pendingWrite') if same_domain else None
    edited = desired != (receipt['enabled'] if known else True) or type(pending) is bool and desired != pending
    wrote = False
    if edited and desired != head['enabled'] and (not desired or known and head['revision'] == receipt['revision']):
        async with character_config_mutation_lock:
            characters = await config.aload_characters()
            role = bound_profile_role(characters, uid)
            if snapshot(role) != original:
                return
            staged = {**(receipt if same_domain else {}), 'owner': owner, 'uid': uid, 'pendingWrite': desired}
            if receipt != staged:
                set_reserved(role, 'profile_sharing_receipt', staged)
                await await_retirement(commit(config.save_characters, characters))
                original = desired, staged
                receipt = staged
        data = canonical({'baseRevision': head['revision'], 'enabled': desired})
        head = checked(await request('PUT', path, data))
        wrote = True
    latest = {'owner': owner, 'uid': uid, 'revision': head['revision'], 'enabled': head['enabled']}
    if (head['enabled'], latest) == original:
        return
    async with character_config_mutation_lock:
        characters = await config.aload_characters()
        role = bound_profile_role(characters, uid)
        current = snapshot(role)
        if current != original and (not wrote or current[1] != receipt):
            return
        if current == original:
            set_reserved(role, 'share_user_profile', head['enabled'])
        set_reserved(role, 'profile_sharing_receipt', latest)
        await await_retirement(commit(config.save_characters, characters))
