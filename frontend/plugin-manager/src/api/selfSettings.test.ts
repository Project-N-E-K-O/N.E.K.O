import { beforeEach, describe, expect, it, vi } from 'vitest'

const requestMock = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
}))

vi.mock('@/utils/request', () => ({ default: requestMock }))

import {
  extractSettingDrift,
  isSelfSettingsTaskId,
  listConsoleQuestions,
  listSettingChanges,
  retryBackupCleanup,
  rollbackSettingChange,
  selfSettingsErrorCode,
} from './selfSettings'

describe('selfSettings API client', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('calls GET /console/self-settings/changes without trailing slash and omits blank filters', async () => {
    requestMock.get.mockResolvedValue({ success: true, changes: [] })

    await listSettingChanges({ limit: 25, lanlan_name: '  Lanlan  ', status: 'applied' })
    expect(requestMock.get).toHaveBeenCalledWith('/console/self-settings/changes', {
      suppressErrorMessage: true,
      params: { limit: 25, lanlan_name: 'Lanlan', status: 'applied' },
    })

    await listSettingChanges({ limit: 0, lanlan_name: '   ', status: '' })
    expect(requestMock.get).toHaveBeenLastCalledWith('/console/self-settings/changes', {
      suppressErrorMessage: true,
      params: {},
    })
  })

  it('retries cleanup using only the encoded change ID', async () => {
    requestMock.post.mockResolvedValue({ success: true })
    await retryBackupCleanup('chg?1')
    expect(requestMock.post).toHaveBeenCalledWith(
      '/console/self-settings/changes/chg%3F1/retry-backup-cleanup', {}, { suppressErrorMessage: true },
    )
  })

  it('calls POST /console/self-settings/changes/{id}/rollback with encoded id and force flag', async () => {
    requestMock.post.mockResolvedValue({ success: true })

    await rollbackSettingChange('chg/123?a=1')
    expect(requestMock.post).toHaveBeenCalledWith(
      '/console/self-settings/changes/chg%2F123%3Fa%3D1/rollback',
      { force: false },
      { suppressErrorMessage: true },
    )

    await rollbackSettingChange('chg-456', { force: true })
    expect(requestMock.post).toHaveBeenLastCalledWith(
      '/console/self-settings/changes/chg-456/rollback',
      { force: true },
      { suppressErrorMessage: true },
    )
  })

  it('extracts 409 setting_drifted from both flat JSONResponse and FastAPI detail payloads', () => {
    expect(extractSettingDrift({
      response: {
        status: 409,
        data: { success: false, code: 'setting_drifted', current_value: 'focus', expected_value: 'off' },
      },
    })).toEqual({
      code: 'setting_drifted',
      current_value: 'focus',
      expected_value: 'off',
    })

    expect(extractSettingDrift({
      response: {
        status: 409,
        data: { detail: { code: 'setting_drifted', current_value: true, expected_value: false } },
      },
    })).toEqual({
      code: 'setting_drifted',
      current_value: true,
      expected_value: false,
    })

    expect(extractSettingDrift({
      response: { status: 409, data: { code: 'already_reverted' } },
    })).toBeNull()
    expect(extractSettingDrift({
      response: { status: 500, data: { code: 'setting_drifted' } },
    })).toBeNull()
  })

  it('extracts backend error codes while ignoring Axios transport codes', () => {
    expect(selfSettingsErrorCode({ response: { data: { code: 'already_reverted' } } })).toBe('already_reverted')
    expect(selfSettingsErrorCode({ response: { data: { detail: { code: 'remote_backend' } } } })).toBe('remote_backend')
    expect(selfSettingsErrorCode({ code: 'ERR_BAD_REQUEST' })).toBeNull()
    expect(selfSettingsErrorCode({ code: 'ECONNABORTED' })).toBeNull()
  })

  it('calls GET /console/questions without trailing slash and identifies self-settings task ids', async () => {
    requestMock.get.mockResolvedValue({ questions: [], agent_unreadable: true })

    const res = await listConsoleQuestions()
    expect(requestMock.get).toHaveBeenCalledWith('/console/questions', { suppressErrorMessage: true })
    expect(res).toEqual({ questions: [], agent_unreadable: true })

    expect(isSelfSettingsTaskId('self-settings:Lanlan:ss-1')).toBe(true)
    expect(isSelfSettingsTaskId('nekopower-enable:Lanlan:q1')).toBe(false)
    expect(isSelfSettingsTaskId('task-1')).toBe(false)
    expect(isSelfSettingsTaskId(null)).toBe(false)
  })
})
