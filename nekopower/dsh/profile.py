# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""What a dsh process is started with: its configuration, environment and directory.

dsh is configured by patches laid over the plugin list of its ``acp``
profile. The one written here (``PATCH_FILE``, next to it the guard) makes a
dsh process fit to run task agents for this host:

* **Nothing is sent anywhere but to the model.** The upload of the session
  log and of the plugin list with every model request, and the feedback
  telemetry, are switched off.
* **The model is reached through the host.** dsh knows one provider, the
  driver's own endpoint on the loopback address (``forward.py``), and a
  fixed set of model names, one per session it can hold. The real endpoint
  and its key never reach dsh.
* **Permissions are the host's.** dsh's own scheme (a sandbox that refuses,
  and a question only when the model asks for more) cannot express the
  host's settings, and its Windows sandbox changes the access rights of the
  working directory. The sandbox is off, and a plugin of a few lines, the
  guard, makes dsh ask before every call of a tool, except those listed
  here as needing no permission. The question reaches the driver as a
  permission request and is decided by the host: for dsh's file and
  command tools by the same code as in the built-in runtime, for the
  gateway's tools by the gateway (before the call, because dsh ends a call
  of such a tool after a minute and a person may take longer to answer),
  and for a tool the driver does not know (one a dsh plugin brought) under
  the host's category for everything else.
* **What cannot work here is not offered**: dsh's subagents (their events and
  questions do not reach a client), plan mode and workflows (they need dsh's
  own interface), changing the working directory (permissions are judged
  against a fixed one), its web search (it needs a key of its vendor) and the
  tools for resources of connected services (the gateway has none).

The guard rests on an internal event of dsh, so one version of dsh is used
(``DSH_VERSION``) and a process whose guard did not report itself is not
used at all (``GUARD_READY``).
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from nekopower.acp.errors import AcpUnavailable

from nekopower import TASK_CONTROL_TOOLS

PROFILE = "acp"
PROVIDER = "nekopower"
PATCH_FILE = "nekopower.patch.yml"
GUARD_FILE = "nekopower-guard.mjs"
# What the guard writes to standard error once dsh has loaded it.
GUARD_READY = "nekopower-guard ready"
DEVICE_VIEW_READY = f"{GUARD_READY} with device view"
# The variable dsh reads the "key" of its one provider from: the token of the
# driver's endpoint, of no use anywhere else.
KEY_VARIABLE = "NEKOPOWER_DSH_ENDPOINT_TOKEN"
# Where ``neko-dsh-plugin`` (``plugin_command``) reaches the host, and what it
# shows there. dsh hands these on to the commands it runs, which it does with
# no variable whose name holds KEY, TOKEN, SECRET or PASSWORD, nor with one
# that starts with ``DSH_``: these names must not.
PLUGINS_URL_VARIABLE = "NEKOPOWER_PLUGINS_URL"
PLUGINS_PASS_VARIABLE = "NEKOPOWER_PLUGINS_PASS"
# What dsh's ``acp`` profile is made of, in this order. Whatever else its list
# of bundles names was added to it.
OWN_BUNDLES: tuple[str, ...] = ("@deepseek-ai/dsh-base", "@deepseek-ai/dsh-acp-app")
# Below the dsh root, beside dsh's home: the plugins the user confirmed to the
# host (``plugins.DshPlugins``). Not in the home, where dsh and pnpm write.
REGISTRY_FILE = "plugins.json"
# The service the gateway is handed to dsh as; the host's own tools are
# ``prompts_nekopower_dsh.HOST_SERVICE``.
GATEWAY_SERVICE = "gateway"

# dsh's tools the built-in runtime's gate has a category for
# (``nekopower.runtime.permissions.classify``): files and commands.
GATED_TOOLS: tuple[str, ...] = ("read", "read_image", "glob", "grep", "write", "edit", "pwsh", "bash")

# dsh's own tools that touch neither files, the shell nor the network and
# are not asked about, as the built-in runtime does not ask about its
# counterparts. (dsh's ``web_fetch`` is not among them: it is switched off,
# see ``build_patch``.)
UNASKED_TOOLS: tuple[str, ...] = (
    "job_list", "job_output", "job_kill",
    "create_goal",
    "get_goal",
    "update_goal",
    "skill",
    "todo_write",
)

# The host's own tools that may have to wait for the user: a web search
# when the user set plugin entries to be asked about, and what a leader hands
# work out by, when it opens a task agent that changes files (the user is
# asked first by default). dsh gives a call less than a minute, so the host
# is asked before the call, as for the gateway's tools, though the rest of
# the host's tools pass unasked.
ASKED_HOST_TOOLS: tuple[str, ...] = ("web_search", "hand_over", "start_team", "more_tools")

# What the guard goes by is a tool's name, nothing else: one of the names
# above, or one that starts with the prefix dsh gives the tools of the host's
# own service, passes unasked; one that starts with the gateway's prefix is
# ruled on as a call of the gateway, which lets it through when it knows no
# such tool. A plugin the user adds to dsh can register a tool under any
# name, these included. That widens nothing, since such a plugin runs inside
# the dsh process with everything that process may do and no sandbox; but
# whoever offers a way to add plugins has to know that asking before a tool
# call is no boundary against one.

# Rows of dsh's plugin list that are switched off; see the module docstring.
# A row a version of dsh does not have is skipped by dsh.
DISABLED_ROWS: tuple[str, ...] = (
    "session-telemetry-otel",
    "plan-mode",
    "tool-subagent",
    "tool-subagent-fork",
    "tool-subagent-control",
    "tool-subagent-list-agents",
    "tool-workflow",
    "workflow-ptc",
    "agent-team",
    "tool-agent-team",
    "mcp-resources",
    "tool-working-directory",
)

CONTROL_CHECK_PREFIX = "nekopower:task-control:"

GUARD_SOURCE = """\
// Written by N.E.K.O (nekopower/dsh/profile.py). Do not edit: it is rewritten at every start.
//
// Makes dsh ask before it carries out a tool call. The question reaches the
// N.E.K.O host as a permission request, and the host decides by its own
// settings. Only the tools named in the configuration pass unasked; without
// a configuration every tool is asked about.
import { AsyncLocalStorage } from 'node:async_hooks'

export const name = 'nekopower-guard'

export function apply(ctx, config) {
  if (config?.deviceViewUrl) installDeviceView(ctx, config.deviceViewUrl)
  const unasked = new Set(Array.isArray(config?.unasked) ? config.unasked : [])
  const prefixes = Array.isArray(config?.unaskedPrefixes) ? config.unaskedPrefixes : []
  const asked = new Set(Array.isArray(config?.asked) ? config.asked : [])
  const controls = new Set(%s)
  ctx.on('tools/pre-execute', async (exec, next) => {
    if (exec.name === config?.fetchTool && exec.parent !== undefined) {
      return {kind: 'deny', reason: 'No authorized program recipient.'}
    }
    if (controls.has(exec.name)) {
      const native = await next()
      if (native.kind === 'deny') return native
      const approval = ctx.get('approval')
      if (!approval || !exec.agent || !exec.callId) return { kind: 'deny', reason: 'missing task control context' }
      const answer = await approval.request({
        agent: exec.agent, toolName: exec.name, callId: '%s' + exec.callId, signal: exec.signal,
      })
      if (answer !== 'allowed-once') return { kind: 'deny', reason: 'task control unavailable' }
      return native
    }
    if (!asked.has(exec.name) && (unasked.has(exec.name) || prefixes.some(prefix => exec.name.startsWith(prefix)))) {
      return next()
    }
    const native = await next()
    if (native.kind !== 'allow') return native
    return { kind: 'ask', reason: 'the N.E.K.O host decides' }
  })
  const executions = new Set(config?.executions ?? [])
  const request = async (session, call, action, text, signal) => {
    const response = await fetch(new URL('/internal/retained-output', config.outputURL), {method: 'POST', redirect: 'error', signal,
      headers: {'Authorization': 'Bearer ' + process.env[config.keyVariable], 'Content-Type': 'application/json'},
      body: JSON.stringify({session, call, action, text})})
    if (!response.ok) throw new Error('Retained output unavailable')
    return response.json()
  }
  // The native job registry advances its cursor inside execute. Keep the
  // unacknowledged result on the owning agent until an authorized read.
  const jobReads = new WeakMap()
  const jobResults = new Map()
  if (executions.size) ctx.on('tools/result', (exec, result) => {
    jobResults.get(identity(exec))?.(result)
  })
  async function withJobRead(exec, execute) {
    if (exec.name !== 'job_output' || !exec.agent || exec.parent !== undefined) return execute()
    let reads = jobReads.get(exec.agent)
    if (!reads) jobReads.set(exec.agent, reads = new Map())
    const id = exec.arguments?.job_id
    let pending = reads.get(id)
    if (!pending) reads.set(id, pending = {})
    const key = identity(exec)
    const previous = pending.turn
    let release, cancelWait
    const done = new Promise(resolve => { release = resolve })
    const cancelled = new Promise(resolve => { cancelWait = resolve })
    const turn = previous ? previous.then(() => done) : done
    pending.turn = turn
    let executing = false
    let expected
    const abort = () => {
      cancelWait()
      if (!executing) finish(false)
    }
    const finish = result => {
      if (jobResults.get(key) !== finish) return
      jobResults.delete(key)
      exec.signal.removeEventListener('abort', abort)
      // A post-execute policy can replace a successful result's content.
      // Acknowledge only the output (or complete locator) in the model view.
      const delivered = expected && result && !result.isError && result.content?.some(block =>
        block.type === 'text' && (block.text === expected ||
          block.text.startsWith(expected.endsWith('\\n') ? expected : expected + '\\n')))
      if (delivered) {
        delete pending.path
        delete pending.text
      }
      release()
      turn.then(() => {
        if (pending.turn === turn && !pending.path && !pending.text) reads.delete(id)
      })
    }
    jobResults.set(key, finish)
    exec.signal.addEventListener('abort', abort, {once: true})
    try {
      if (previous && !exec.signal.aborted) await Promise.race([previous, cancelled])
      exec.signal.throwIfAborted()
      executing = true
      const result = await execute(pending)
      if (!result.isError) expected = result.value?.text
      return result
    } catch (error) {
      finish(false)
      throw error
    } finally {
      executing = false
      if (exec.signal.aborted) finish(false)
    }
  }
  const projections = new Map()
  const identity = exec => JSON.stringify([exec.agent?.session.header.id, exec.callId])
  const textOnly = (exec, text) => {
    const value = exec.name === 'grep' ? {matches: []} : {path: '', offset: 1, lines: [], totalLines: 0}
    return {value, content: [{type: 'text', text}]}
  }
  if (executions.size) ctx.on('tools/post-execute', async (exec, result, next) => {
    const key = identity(exec)
    const text = projections.get(key)
    projections.delete(key)
    const decision = await next()
    return text !== undefined && decision.kind === 'accept' && !result.isError && !exec.signal.aborted
      ? {...decision, content: [{type: 'text', text}]} : decision
  })
  // Native notices are queued independently of the command. Keep the wake
  // and job id; fetch labels and output through the guarded job tools.
  if (executions.size) ctx.on('agent/created', ({agent}) => {
    for (const method of ['followup', 'inject']) {
      const send = agent[method].bind(agent)
      agent[method] = (message, ...args) => {
        if (message?.source?.kind !== 'tool-jobs') return send(message, ...args)
        const id = /^background job ([a-zA-Z0-9_-]+)(?: |$)/.exec(message.content?.[0]?.text ?? '')?.[1]
        const text = id ? 'Background job ' + id + ' finished. Use job_output.' : 'A job finished. Use job_list.'
        return send({...message, content: [{type: 'text', text}], source: {...message.source, summary: text}}, ...args)
      }
    }
  })
  const hint = 'Use grep with a keyword to search this path in sections.'
  const failed = message => ({isError: true, error: {message}, content: [{type: 'text', text: message}]})
  const nativeRead = new AsyncLocalStorage()
  let boundedReads = false
  if (executions.has('read')) ctx.inject(['fs'], scoped => {
    const fs = scoped.get('fs')
    const read = fs.readText, stream = fs.streamText
    async function bounded(provider, target, signal) {
      let bytes
      try { bytes = await provider.readBytes(target, signal, config.readBytes) }
      catch (error) {
        if (error.code === 'FS_TOO_LARGE') throw new Error(hint)
        throw error
      }
      if (bytes.length > config.readBytes) throw new Error(hint)
      if (bytes.subarray(0, 8192).includes(0)) throw new Error('Cannot read a binary file.')
      return new TextDecoder('utf-8', {fatal: true}).decode(bytes)
    }
    fs.readText = function(target, signal) {
      return nativeRead.getStore() ? bounded(this, target, signal) : read.call(this, target, signal)
    }
    fs.streamText = async function(target, signal) {
      if (!nativeRead.getStore()) return stream.call(this, target, signal)
      const text = await bounded(this, target, signal)
      return (async function* () { yield text })()
    }
    boundedReads = true
    scoped.on('dispose', () => { boundedReads = false; fs.readText = read; fs.streamText = stream })
  })
  if (executions.size) ctx.inject(['spillStore'], scoped => {
    const store = scoped.get('spillStore')
    const save = store.saveText
    store.saveText = async function(input) {
      if (!executions.has(input.source?.toolName)) return save.call(this, input)
      const ref = await request(input.owner.sessionId, input.source.callId, 'save', input.content)
      return {locator: ref.path, bytes: Buffer.byteLength(input.content), retrievalHint: hint}
    }
    scoped.on('dispose', () => { store.saveText = save })
  })
  if (executions.size) ctx.on('tools/execute', async (exec, next) => {
    if (exec.name === config.fetchTool) {
      if (exec.parent !== undefined) return failed('No authorized program recipient.')
      const result = await request(exec.agent.session.header.id, exec.callId, 'fetch', undefined, exec.signal)
      if (result.isError) return failed(result.content[0].text)
      return {value: {content: result.content}, content: result.content}
    }
    if (!executions.has(exec.name)) return next()
    const confirm = async phase => {
      const approval = ctx.get('approval')
      if (!approval || !exec.agent || exec.signal.aborted) return false
      const response = await approval.request({agent: exec.agent, toolName: exec.name,
        callId: 'nekopower-exec/' + phase + '/' + exec.callId, signal: exec.signal})
      return response === 'allowed-once' && !exec.signal.aborted
    }
    const refused = () => {
      const message = 'The tool result could not be delivered.'
      return {isError: true, error: {message}, content: [{type: 'text', text: message}]}
    }
    return withJobRead(exec, async pending => {
      if (!await confirm(exec.parent === undefined ? 'direct' : 'nested')) return refused()
      const session = exec.agent.session.header.id
      let result, display
      try {
        if (exec.name === 'read' || exec.name === 'grep') {
          const saved = await request(session, exec.callId, 'read', undefined, exec.signal)
          if (saved.error) result = failed(saved.error)
          else if (typeof saved.text === 'string') { display = saved.text; result = textOnly(exec, display) }
        }
        if (pending) {
          // Always run the native read with this call's wait and timeout.
          // A refused batch contributes only its unread text, never stale status.
          const latest = await next()
          if (latest.isError) result = latest
          else {
            pending.text = (pending.text ?? '') + (latest.value.text ?? '')
            if ((pending.path && pending.text) || Buffer.byteLength(pending.text) > config.readBytes) {
              const ref = await request(session, exec.callId, 'save_job', {prefix: pending.path, delta: pending.text})
              pending.path = ref.path
              pending.text = ''
            }
            result = {value: {...latest.value, text: pending.path ? hint + ' ' + pending.path : pending.text}}
          }
        } else {
          if (!result && exec.name === 'read') {
            result = boundedReads ? await nativeRead.run(true, next) : failed('The bounded reader is unavailable.')
          } else result ??= await next()
        }
        if (exec.name === 'job_list' && Array.isArray(result.value)) {
          const allowed = new Set((await request(session, exec.callId, 'list')).ids)
          result = {value: result.value.filter(job => allowed.has(job.id))}
        }
        if (['pwsh', 'bash'].includes(exec.name) && typeof result.value?.jobId === 'string') {
          await request(session, exec.callId, 'job', result.value.jobId)
        }
        const text = result.content?.filter(block => block.type === 'text').map(block => block.text).join('\\n') ?? ''
        if (exec.name === 'grep' && display === undefined && Array.isArray(result.value?.matches)) {
          const hits = result.value.matches
          const full = hits.map(m => m.path + ':' + m.lineNumber + ': ' + m.line).join('\\n')
          if (hits.length > 250 || Buffer.byteLength(full) > config.readBytes) {
            const ref = await request(session, exec.callId, 'save', full)
            const tail = '\\n\\n' + hint + ' ' + ref.path
            const head = []
            let bytes = Buffer.byteLength(tail)
            for (const m of hits.slice(0, 250)) {
              const line = m.path + ':' + m.lineNumber + ': ' + m.line
              bytes += Buffer.byteLength(line) + 1
              if (bytes > config.readBytes) break
              head.push(line)
            }
            display = head.join('\\n') + tail
            result = textOnly(exec, display)
          }
        }
        if (display === undefined && ['read', 'grep'].includes(exec.name) && Buffer.byteLength(text) > config.readBytes) {
          const ref = await request(session, exec.callId, 'save', text)
          display = hint + ' ' + ref.path
          result = textOnly(exec, display)
        }
      } catch {
        result = failed('The tool result could not be delivered.')
      }
      if (!await confirm(result.isError ? 'failed' : 'completed')) return refused()
      if (display !== undefined && !result.isError) projections.set(identity(exec), display)
      return result
    })
  })
  process.stderr.write((config?.deviceViewUrl ? '%s' : '%s') + '\\n')
}
""" % (json.dumps(sorted(TASK_CONTROL_TOOLS)), CONTROL_CHECK_PREFIX, DEVICE_VIEW_READY, GUARD_READY)


# dsh assembles schemas *before* its pre-step compaction and prepares the model
# request *afterwards*. Keep the actual assembled array for that request so a
# successful summary takes effect immediately, including overflow retries.
GUARD_SOURCE += """
function installDeviceView(ctx, url) {
  const views = new WeakMap()
  const prefix = 'mcp__gateway__'
  const device = name => name === prefix + 'computer' || name.startsWith(prefix + 'browser_')
  function groupsOf(tools) {
    const groups = new Set()
    for (const tool of tools) {
      if (tool.name === prefix + 'computer') groups.add('keyboard_mouse')
      if (tool.name.startsWith(prefix + 'browser_')) groups.add('browser')
    }
    return [...groups]
  }
  ctx.on('system-prompt/assemble', async (_assembly, { agent }, next) => {
    const assembly = await next()
    if (agent && assembly.tools.some(tool => device(tool.name))) {
      const session = agent.session
      const view = views.get(session) || { epoch: 0, dirty: false, allowed: null }
      view.unfiltered = assembly.tools
      view.assembly = { ...assembly }
      views.set(session, view)
      return view.assembly
    }
    return assembly
  })
  ctx.on('session/event', (session, event) => {
    const view = views.get(session)
    if (view && event.type === 'assistant/message' && !event.data.interrupted) {
      // Only the ordinary agent loop commits this event. An overflow, network
      // failure or interrupted stream is an attempt; a summary is separate.
      view.shown = { groups: groupsOf(view.assembly.tools), turn: event.data.turn }
    }
    if (view && event.type === 'compaction/end' && event.data.error === undefined) {
      view.idleCycle = view.endSinceRequest === true
      view.endSinceRequest = true
      view.epoch++
      view.dirty = true
    }
  })
  ctx.on('tools/result', (exec, result) => {
    const view = views.get(exec.agent?.session)
    if (view?.hidden && !result.isError && exec.name === prefix + 'capability_search' && exec.arguments?.group) {
      view.dirty = true
    }
  })
  ctx.on('agent/request', async ({ agent, turn, signal }, next) => {
    const view = views.get(agent.session)
    if (!view?.epoch || !view.assembly || view.disabled) return next()
    // The agent cannot dispatch a device between two summaries without a model
    // step. A later attempt with intervening work must not claim that proof.
    const idleCycle = view.idleCycle === true && view.endSinceRequest === true
    view.endSinceRequest = false
    if (view.dirty || (view.hidden && view.turn !== turn)) {
      try {
        const status = { session: agent.session.id, epoch: view.epoch, refresh: view.dirty }
        if (view.turn === undefined) status.registered = groupsOf(view.unfiltered)
        if (idleCycle) status.idleCycle = true
        if (view.shown?.groups.length) {
          status.shown = view.shown.groups
          if (view.shown.turn === turn) status.sameTurn = true
        }
        const response = await fetch(url, {
          method: 'POST', redirect: 'error', signal: AbortSignal.any([signal, AbortSignal.timeout(5000)]),
          headers: {
            Authorization: 'Bearer ' + process.env.NEKOPOWER_DSH_ENDPOINT_TOKEN,
            'Content-Type': 'application/json',
          },
          body: JSON.stringify(status),
        })
        if (response.ok) {
          const names = await response.json()
          if (names === null) view.disabled = true
          if (Array.isArray(names)) view.allowed = new Set(names.map(name => prefix + name))
          view.dirty = false
          view.turn = turn
        }
      } catch {
        // A failed refresh keeps the last confirmed view and retries next request.
      }
    }
    if (view.allowed !== null) {
      // The previous request may have frozen its schema array, while an
      // overflow retry still reuses the assembly. Preserve that history.
      const source = view.unfiltered
      const visible = source.filter(tool => !device(tool.name) || view.allowed.has(tool.name))
      view.hidden = visible.length !== source.length
      view.assembly.tools = view.hidden ? visible : source
    }
    return next()
  })
}
"""


class DshUnavailable(AcpUnavailable):
    """dsh cannot be used on this computer, or for this session; the text says why."""


class DshPluginError(RuntimeError):
    """A plugin of dsh could not be added, removed or switched.

    ``code`` is for a page, which has words of its own for it; the text says
    what happened, in English, with what dsh or pnpm said of it.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


# In a session directory: which dsh session belongs to it. The host looks
# whether it is there (``nekopower.host.paths.DSH_SESSION_NAME``); a test keeps
# the two names the same.
SESSION_FILE = "dsh-session.json"


@dataclass(frozen=True, slots=True)
class DshLaunch:
    """What is needed to start a dsh process: its executable and its home directory."""

    executable: Path
    home: Path
    # Arguments in front of dsh's own; see ``launch_arguments``.
    leading: tuple[str, ...] = ()
    # Directories put in front of the PATH of the process, and so of the
    # commands it runs: where ``neko-dsh-plugin`` is (``plugin_command``).
    path: tuple[Path, ...] = ()
    # Where the plugins the user confirmed are noted (``REGISTRY_FILE``); None: nowhere, so none is.
    registry: Path | None = None


@dataclass(frozen=True, slots=True)
class Shape:
    """What of a model's configuration a dsh process is started with and cannot change later.

    Everything else of a session's model (its endpoint, its key, its name)
    is applied per request by the driver's endpoint.
    """

    context_window: int
    max_output_tokens: int
    supports_images: bool
    # The part of the window a conversation may fill before dsh sums it up.
    compact_ratio: float = 0.85


def slot_model(index: int) -> str:
    """Return the model name dsh uses for the session in slot ``index``."""
    return f"slot-{index}"


def model_option(index: int) -> str:
    """Return the value of dsh's model option that selects slot ``index``."""
    # Exactly as dsh writes it: a JSON array without spaces.
    return json.dumps([PROVIDER, slot_model(index)], separators=(",", ":"))


def build_patch(*, shape: Shape, endpoint: str, slots: int, home: Path,
                managed_execution: bool = False) -> list[dict[str, Any]]:
    """Return the patch a dsh process is started with.

    ``endpoint`` is the driver's model endpoint as dsh is to call it (an
    address on the loopback interface ending in ``/v1``). A patch replaces
    the whole configuration of the row it names.
    """
    from config.nekopower_settings import DSH_MODEL_RETRIES, DSH_SPILL_KEPT_DAYS, FIRST_TURN_DEVICE_TOOLS
    from nekopower.runtime.execution import JOB_TOOLS
    from nekopower.runtime.tools.fs import READ_MAX_BYTES
    from config.prompts.prompts_nekopower import TASK_AGENT_IDENTITY
    from config.prompts.prompts_nekopower_dsh import DSH_HOST_TOOLS_SECTION, HOST_TOOL_PREFIX

    # The built-in runtime's margin (design section 8.9): dsh's fixed 65536
    # leaves nothing, or less than nothing, of a small window.
    from nekopower.runtime.context import headroom_of

    headroom = headroom_of(shape.context_window)
    # A fresh home is initialized with the pinned stock ACP recipe on launch.
    # With a pre-existing custom recipe, leave every plugin hook untouched.
    device_view = FIRST_TURN_DEVICE_TOOLS and (
        not (home / "profiles" / PROFILE).exists() or uses_stock_tool_presentation(home)
    )
    models = [
        {
            "id": slot_model(index),
            "name": "task agent model",
            "contextWindow": shape.context_window,
            "maxTokens": shape.max_output_tokens,
            "input": ["text", "image"] if shape.supports_images else ["text"],
        }
        for index in range(slots)
    ]
    rows: list[dict[str, Any]] = [
        {
            "id": "llm-pi-ai",
            "config": {
                "providers": {
                    PROVIDER: {
                        "api": "openai-completions",
                        "baseURL": endpoint,
                        "apiKeyEnv": KEY_VARIABLE,
                        # The endpoint speaks plain chat completions; what a
                        # provider wants beyond that is added there.
                        "compat": {
                            "supportsStore": False,
                            "supportsDeveloperRole": False,
                            "supportsUsageInStreaming": True,
                        },
                        "retryPolicy": {"mode": "normal", "maxRetries": DSH_MODEL_RETRIES},
                        "models": models,
                    }
                }
            },
        },
        {"id": "acp", "config": {"provider": PROVIDER, "model": slot_model(0)}},
        {"id": "agent-default-model", "config": {"provider": PROVIDER, "model": slot_model(0)}},
        {"id": "session-log-deepseek", "config": {"enabled": False}},
        {"id": "plugin-package-inventory-deepseek", "config": {"enabled": False}},
        {
            "id": "system-prompt",
            "config": {
                "includeHarnessIdentity": False,
                "personaPrefix": TASK_AGENT_IDENTITY,
                # One for every session of the process: what only some are
                # offered (the subagent tools) is told in a session's first
                # message instead; see ``driver._first_message``.
                "personaSuffix": DSH_HOST_TOOLS_SECTION,
            },
        },
        # Neither of dsh's web tools: its search needs its vendor's key, and
        # its fetch reaches every address. The host's ``web_fetch`` and
        # ``web_search`` are offered through the host's service instead; that
        # ``web_fetch`` reaches public addresses only, as in the built-in runtime.
        {"id": "tool-web", "config": {"search": False, "fetch": False}},
        {"id": "sandbox-policy", "config": {"mode": "danger-full-access"}},
        {"id": "approval", "config": {"policy": "ask"}},
        {
            "id": "permission",
            "config": {
                "presets": {PROVIDER: {"sandbox": "danger-full-access", "approval": "ask"}},
                "defaultPreset": PROVIDER,
            },
        },
        {
            "id": "compaction-basic",
            "config": {
                # As in the built-in runtime: summed up from this part of the
                # window on, and no later than where the output and the
                # margin begin.
                "thresholdRatio": shape.compact_ratio,
                "headroomTokens": headroom,
                "maxTokens": min(shape.max_output_tokens, max(1, headroom)),
            },
        },
        {"id": "spill-local", "config": {"root": str(spill_dir(home)), "cleanupPeriodDays": DSH_SPILL_KEPT_DAYS}},
        *({"id": row, "disabled": True} for row in DISABLED_ROWS),
        {
            "insert": [
                {
                    "id": "nekopower-guard",
                    "name": f"./{GUARD_FILE}",
                    # The host's own tools ask the host themselves when they
                    # need to; everything else not listed is asked about.
                    "config": {
                        **({"executions": [*GATED_TOOLS, "job_list", "job_output", "job_kill"],
                            "outputURL": endpoint,
                            "keyVariable": KEY_VARIABLE, "readBytes": READ_MAX_BYTES,
                            "fetchTool": HOST_TOOL_PREFIX + "web_fetch"} if managed_execution else {}),
                        "unasked": [name for name in UNASKED_TOOLS if not managed_execution or name not in JOB_TOOLS],
                        "unaskedPrefixes": [HOST_TOOL_PREFIX],
                        "asked": [f"{HOST_TOOL_PREFIX}{name}" for name in ASKED_HOST_TOOLS]
                                 + ([f"{HOST_TOOL_PREFIX}web_fetch"] if managed_execution else []),
                        **({"deviceViewUrl": f"{endpoint}/device-tools"} if device_view else {}),
                    },
                }
            ]
        },
    ]
    return rows


def spill_dir(home: Path) -> Path:
    """Return where dsh keeps the full text of results too long for the context."""
    return home / "spill"


def session_spill_dir(home: Path, dsh_session: str) -> Path:
    """Return where dsh keeps such results of one of its sessions.

    As dsh names it (``spill-local``): below the root, a directory named
    after the first twelve hex digits of the SHA-256 of the session's id.
    """
    digest = hashlib.sha256(dsh_session.encode("utf-8")).hexdigest()[:12]
    return spill_dir(home) / f"session-{digest}"


def config_dir(home: Path) -> Path:
    """Return the directory the patch and the guard are written to."""
    return home / "nekopower"


def profile_dir(home: Path) -> Path:
    """Return the directory of the profile dsh is started with."""
    return home / "profiles" / PROFILE


def dependencies_of(package: Any) -> dict[str, str]:
    """Return the packages a profile's ``package.json`` depends on and where each is from, as pnpm wrote it."""
    merged: dict[str, str] = {}
    for field in ("devDependencies", "dependencies", "optionalDependencies"):
        listed = package.get(field) if isinstance(package, dict) else None
        if isinstance(listed, dict):
            merged.update((str(name), str(source)) for name, source in listed.items())
    return merged


def added_bundles(home: Path) -> dict[str, str | None] | None:
    """Blocking: return what was added to dsh's own ACP profile, or None when it is not that profile.

    Each bundle beside dsh's own, with the dependency pnpm got it as (a
    version range, ``link:`` and a directory), or None for one that is no
    dependency (one inside dsh's program). Nothing at all is the profile as
    dsh made it. None when the profile was changed any other way, or cannot
    be read: dsh's own bundles not first and in their order, a bundle named
    twice, another setting beside the list, or a Cordis file that says
    anything (one changes or replaces any part of dsh, a plugin's settings
    included).
    """
    directory = profile_dir(home)
    try:
        package = json.loads((directory / "package.json").read_text(encoding="utf-8"))
        settings = package["dsh"]["profile"]
        bundles = settings["bundles"]
        if set(settings) != {"bundles"} or not isinstance(bundles, list) or any(not isinstance(n, str) for n in bundles):
            return None
        if tuple(bundles[: len(OWN_BUNDLES)]) != OWN_BUNDLES or len(set(bundles)) != len(bundles):
            return None
        for filename in ("cordis.yml", "cordis.patch.yml"):
            lines = (directory / filename).read_text(encoding="utf-8").splitlines()
            if "".join(line.partition("#")[0].strip() for line in lines) != "[]":
                return None
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None
    sources = dependencies_of(package)
    return {name: sources.get(name) for name in bundles[len(OWN_BUNDLES) :]}


def uses_stock_tool_presentation(home: Path) -> bool:
    """The pinned stock ACP recipe sends active MCP schemas natively on new and resume.

    A custom Cordis patch or agent preset can present tools through run_code
    instead, or filter the scope. Leave those routes on normal discovery. A
    plugin can do either as well, whoever confirmed it: this says nothing of
    trust, which ``has_only_confirmed_plugins`` does.
    """
    return added_bundles(home) == {}


def confirmed_plugins(registry: Path | None) -> dict[str, str | None]:
    """Blocking: return the plugins the user confirmed to the host, each with where it was from then.

    Nothing of a file that is missing or cannot be made out: a plugin counts
    as confirmed only when the file says so.
    """
    if registry is None:
        return {}
    try:
        listed = json.loads(registry.read_text(encoding="utf-8"))["plugins"]
        return {
            name: entry["source"]
            for name, entry in listed.items()
            if entry["source"] is None or isinstance(entry["source"], str)
        }
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return {}


def has_only_confirmed_plugins(home: Path, registry: Path | None) -> bool:
    """Blocking: whether dsh's profile is its own plus, at most, plugins the user confirmed to the host.

    What the host asks before it lets a commission in dsh do more than work
    on the files of its directory: the host vouches for the model each result
    is given to, and code nobody told it of could pass it on elsewhere. The
    user was told that a plugin has all the rights of dsh when they confirmed
    it (``config/prompts/prompts_nekopower_brain.py``, ``dsh_plugin_add``).

    A plugin counts by its name and by where it is from: the same name from
    another source is another plugin. Which of the confirmed ones are on, and
    in which order, is the user's to choose.
    """
    added = added_bundles(home)
    if added is None:
        return False
    confirmed = confirmed_plugins(registry)
    return all(name in confirmed and confirmed[name] == source for name, source in added.items())


def installed_manifest(home: Path, name: str) -> dict[str, Any]:
    """Blocking: return the ``package.json`` of a package installed in dsh's profile; nothing when there is none."""
    try:
        data = json.loads((profile_dir(home) / "node_modules" / name / "package.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


# One plugin that is switched on: its name, where it is from, its version, and whether the user confirmed it.
PluginState = tuple[str, "str | None", str, bool]


def plugin_state(home: Path, registry: Path | None) -> tuple[PluginState, ...]:
    """Blocking: return the plugins a dsh process started now would be given, in order.

    dsh reads its plugins only when it starts: one that was started with
    others than these has to be started again for a change to count.
    """
    try:
        package = json.loads((profile_dir(home) / "package.json").read_text(encoding="utf-8"))
        bundles = package["dsh"]["profile"]["bundles"]
        names = [name for name in bundles if isinstance(name, str) and name not in OWN_BUNDLES]
    except (OSError, ValueError, TypeError, KeyError):
        return ()
    sources = dependencies_of(package)
    confirmed = confirmed_plugins(registry)
    return tuple(
        (
            name,
            sources.get(name),
            str(installed_manifest(home, name).get("version") or ""),
            name in confirmed and confirmed[name] == sources.get(name),
        )
        for name in names
    )


def write_profile(home: Path, patch: list[dict[str, Any]], *, tag: str = "") -> Path:
    """Write the patch and the guard below ``home`` and return the patch's path. Blocking.

    The patch is JSON, which dsh reads as the YAML it expects. Both files
    are written anew at every start, so what a user or a plugin changed in
    them does not last. ``tag`` tells the patches of processes apart that
    run at the same time with different shapes.
    """
    directory = config_dir(home)
    directory.mkdir(parents=True, exist_ok=True)
    (home / "agents").mkdir(parents=True, exist_ok=True)
    (directory / GUARD_FILE).write_text(GUARD_SOURCE, encoding="utf-8")
    name = PATCH_FILE if not tag else PATCH_FILE.replace(".patch.", f"-{tag}.patch.")
    path = directory / name
    path.write_text(json.dumps(patch, ensure_ascii=False, indent=1), encoding="utf-8")
    return path


def launch_arguments(executable: Path, patch: Path, leading: tuple[str, ...] = ()) -> list[str]:
    """Return the command line of a dsh process serving ACP.

    ``leading`` goes in front of dsh's own arguments: nothing for the
    program as it is released, the script for one run by an interpreter.
    """
    return [str(executable), *leading, "--profile", PROFILE, "--patch", str(patch)]


def child_environment(
    base: Mapping[str, str], *, home: Path, token: str, path: tuple[Path, ...] = (), extra: Mapping[str, str] | None = None
) -> dict[str, str]:
    """Return the environment of a dsh process.

    The host's environment, as the built-in runtime's commands get it
    (without injected BLAS defaults or internal N.E.K.O. control secrets: dsh
    hands this environment on to the commands it runs for the user), without
    what would configure dsh or its vendor's services behind the host's back,
    and with dsh's directories set to ours. ``path`` goes in front of the PATH
    (``DshLaunch.path``); ``extra`` is added last. Without a ``token`` (dsh run
    for something else than to serve sessions) there is no key to a model.
    """
    # Imported here, as this package does with ``config`` and runtime helpers
    # everywhere: reading the profile should not load the whole configuration.
    from nekopower.runtime.tools.procs import env_for_task_agent_subprocess

    environment = {
        name: value
        for name, value in env_for_task_agent_subprocess(base).items()
        if not name.upper().startswith(("DSH_", "DEEPSEEK_"))
    }
    environment.update(dsh_directories(home))
    environment.pop(KEY_VARIABLE, None)
    if token:
        environment[KEY_VARIABLE] = token
    environment.update(extra or {})
    if path:
        # Windows names the variable in any case, and a copy of its
        # environment keeps the case it was given in.
        name = next((key for key in environment if key.upper() == "PATH"), "PATH")
        environment[name] = os.pathsep.join([*(str(entry) for entry in path), environment.get(name, "")]).rstrip(
            os.pathsep
        )
    return environment


def dsh_directories(home: Path) -> dict[str, str]:
    """Return the variables that point dsh at the data root's directories, ``home`` being its home.

    dsh takes every ``DSH_`` variable out of the environment of the commands
    it runs, so a dsh started by one of them would use the user's own home.
    """
    return {
        "DSH_HOME": str(home),
        # The user's own ``~/.agents`` (rules and skills for other tools) is
        # not read: a task agent gets its rules from the host.
        "DSH_AGENTS_HOME": str(home / "agents"),
        "DSH_TELEMETRY_DISABLED": "1",
        # What dsh downloads for its plugins, and what its executable unpacks
        # of itself, stay below the directory an uninstall removes.
        "DSH_RESOURCE_CACHE": str(home.parent / "resources"),
        "PKG_NATIVE_CACHE_PATH": str(home.parent / "cache"),
    }


def start_directory(home: Path) -> Path:
    """Return the directory a dsh process is started in, creating it. Blocking.

    dsh reads a ``.env`` from the directory it is started in, so it is one of
    ours. On Windows it has to be on drive C: the executable looks for the
    files packed into it below ``C:\\snapshot`` whatever drive it runs on,
    and a session cannot be created when it was started elsewhere. The
    working directory of a session is another matter and can be anywhere.
    """
    if sys.platform != "win32":
        directory = home / "start"
        directory.mkdir(parents=True, exist_ok=True)
        return directory
    candidates = [home / "start", Path(tempfile.gettempdir()) / "nekopower-dsh"]
    system_root = os.environ.get("SystemRoot")
    if system_root:
        candidates.append(Path(system_root) / "Temp" / "nekopower-dsh")
    for candidate in candidates:
        if Path(os.path.abspath(candidate)).drive.upper() != "C:":
            continue
        try:
            candidate.mkdir(parents=True, exist_ok=True)
        except OSError:
            continue
        return candidate
    raise DshUnavailable("dsh has to be started from a directory on drive C:, and none could be made")
