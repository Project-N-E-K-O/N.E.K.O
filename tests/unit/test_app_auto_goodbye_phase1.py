import json
import shutil
import subprocess
import textwrap
from pathlib import Path
from tests.static_app_parts import read_js_parts

from main_routers import pages_router

from tests.support.shell_template import expand_init_domains
from tests.node_harness import run_node_script


PROJECT_ROOT = Path(__file__).resolve().parents[2]
APP_AUTO_GOODBYE_PATH = PROJECT_ROOT / "static" / "app" / "app-auto-goodbye.js"
APP_INTERPAGE_PATH = PROJECT_ROOT / "static" / "app" / "app-interpage"
INDEX_TEMPLATE_PATH = PROJECT_ROOT / "templates" / "index.html"
CHAT_TEMPLATE_PATH = PROJECT_ROOT / "templates" / "chat.html"


def _run_node_harness(script: str) -> subprocess.CompletedProcess[str]:
    node_path = shutil.which("node")
    if not node_path:
        raise AssertionError("node is required to run app-auto-goodbye harness tests")

    return run_node_script(
        node_path,
        script,
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


def test_app_auto_goodbye_phase1_harness():
    script = textwrap.dedent(
        f"""
        const fs = require('node:fs');
        const vm = require('node:vm');

        const source = require(process.cwd() + "/tests/helpers/flat-domain-source.cjs").flatDomainScript({json.dumps(str(APP_AUTO_GOODBYE_PATH))});

        class EventTargetLike {{
          constructor() {{
            this.listeners = new Map();
          }}
          addEventListener(type, handler) {{
            if (!this.listeners.has(type)) this.listeners.set(type, []);
            this.listeners.get(type).push(handler);
          }}
          dispatchEvent(event) {{
            event.target = this;
            const handlers = this.listeners.get(event.type) || [];
            for (const handler of handlers.slice()) {{
              handler.call(this, event);
            }}
            return true;
          }}
        }}

        class CustomEventLike {{
          constructor(type, init = {{}}) {{
            this.type = type;
            this.detail = init.detail;
          }}
        }}

        function createHarness(pathname, options = {{}}) {{
          let now = 0;
          let nextIntervalId = 1;
          const intervals = new Map();
          const goodbyeEvents = [];
          const win = new EventTargetLike();
          const doc = new EventTargetLike();
          let focused = options.focused !== false;
          let visibilityState = options.visibilityState || 'visible';
          let barrierResolved = options.barrierResolved === true;
          let resolveBarrier = null;
          const barrierPromise = barrierResolved
            ? Promise.resolve()
            : new Promise((resolve) => {{
                resolveBarrier = () => {{
                  barrierResolved = true;
                  resolve();
                }};
              }});

          function createNode(config = {{}}) {{
            const classes = new Set(config.classes || []);
            const node = {{
              hidden: config.hidden === true,
              dataset: Object.assign({{}}, config.dataset || {{}}),
              style: Object.assign({{
                display: 'block',
                visibility: 'visible',
                opacity: '1',
              }}, config.style || {{}}),
              classList: {{
                contains(name) {{
                  return classes.has(name);
                }},
                add(name) {{
                  classes.add(name);
                }},
                remove(name) {{
                  classes.delete(name);
                }},
                toggle(name, force) {{
                  if (force === true) {{
                    classes.add(name);
                    return true;
                  }}
                  if (force === false) {{
                    classes.delete(name);
                    return false;
                  }}
                  if (classes.has(name)) {{
                    classes.delete(name);
                    return false;
                  }}
                  classes.add(name);
                  return true;
                }},
              }},
              getBoundingClientRect() {{
                if (
                  node.hidden
                  || node.style.display === 'none'
                  || node.style.visibility === 'hidden'
                  || node.style.opacity === '0'
                ) {{
                  return {{ width: 0, height: 0 }};
                }}
                return {{
                  width: Number.isFinite(config.width) ? config.width : 32,
                  height: Number.isFinite(config.height) ? config.height : 32,
                }};
              }},
            }};
            return node;
          }}

          const selectorNodes = new Map();
          const elementsById = new Map();
          const resetSessionButton = createNode();
          resetSessionButton.id = 'resetSessionButton';
          const screenButton = createNode();
          screenButton.id = 'screenButton';
          elementsById.set('resetSessionButton', resetSessionButton);
          elementsById.set('screenButton', screenButton);

          doc.body = createNode({{ classes: options.bodyClasses || [] }});
          doc.readyState = 'complete';
          doc.visibilityState = visibilityState;
          doc.hasFocus = () => focused;
          doc.getElementById = (id) => elementsById.get(id) || null;
          doc.querySelectorAll = (selector) => selectorNodes.get(selector) || [];

          win.document = doc;
          win.location = {{ pathname }};
          win.appConst = {{}};
          const sentMessages = [];
          win.appState = {{ socket: {{
            readyState: 0,
            send(payload) {{
              try {{
                sentMessages.push(JSON.parse(payload));
              }} catch (_) {{
                sentMessages.push(payload);
              }}
            }},
          }} }};
          win.live2dManager = {{ _goodbyeClicked: false }};
          win.vrmManager = {{ _goodbyeClicked: false }};
          win.mmdManager = {{ _goodbyeClicked: false }};
          win._agentTaskMap = new Map();
          win._openedWindows = {{}};
          win.NekoHomeTutorialFeatureController = null;
          win.isMicStarting = false;
          win.waitForStorageLocationStartupBarrier = () => barrierPromise;
          win.setInterval = (fn) => {{
            const id = nextIntervalId++;
            intervals.set(id, fn);
            return id;
          }};
          win.clearInterval = (id) => intervals.delete(id);
          win.dispatchEvent = EventTargetLike.prototype.dispatchEvent.bind(win);
          win.addEventListener = EventTargetLike.prototype.addEventListener.bind(win);
          win.removeEventListener = () => {{}};
          doc.addEventListener = EventTargetLike.prototype.addEventListener.bind(doc);
          doc.dispatchEvent = EventTargetLike.prototype.dispatchEvent.bind(doc);
          win.getComputedStyle = (node) => {{
            const style = node && node.style ? node.style : {{}};
            return {{
              display: typeof style.display === 'string' ? style.display : 'block',
              visibility: typeof style.visibility === 'string' ? style.visibility : 'visible',
              opacity: typeof style.opacity === 'string' ? style.opacity : '1',
            }};
          }};

          // Simulate the existing goodbye / return base chain.
          const applySurfaceGoodbye = (event) => {{
            if (options.applyGoodbyeImmediately !== false) {{
              win.live2dManager._goodbyeClicked = true;
              win.vrmManager._goodbyeClicked = true;
              win.mmdManager._goodbyeClicked = true;
            }}
            goodbyeEvents.push(event.detail || {{}});
          }};
          if (options.goodbyeListenerOrder !== 'after-controller') {{
            win.addEventListener('live2d-goodbye-click', applySurfaceGoodbye);
          }}
          win.addEventListener('live2d-return-click', () => {{
            win.live2dManager._goodbyeClicked = false;
            win.vrmManager._goodbyeClicked = false;
            win.mmdManager._goodbyeClicked = false;
          }});
          win.addEventListener('vrm-return-click', () => {{
            win.live2dManager._goodbyeClicked = false;
            win.vrmManager._goodbyeClicked = false;
            win.mmdManager._goodbyeClicked = false;
          }});
          win.addEventListener('mmd-return-click', () => {{
            win.live2dManager._goodbyeClicked = false;
            win.vrmManager._goodbyeClicked = false;
            win.mmdManager._goodbyeClicked = false;
          }});

          const context = {{
            window: win,
            document: doc,
            console,
            CustomEvent: CustomEventLike,
            WebSocket: {{ OPEN: 1 }},
            Date: {{ now: () => now }},
            Math,
            Promise,
            Map,
            Set,
          }};

          vm.createContext(context);
          vm.runInContext(source, context);
          if (options.goodbyeListenerOrder === 'after-controller') {{
            win.addEventListener('live2d-goodbye-click', applySurfaceGoodbye);
          }}

          return {{
            win,
            doc,
            goodbyeEvents,
            sentMessages,
            now() {{
              return now;
            }},
            advance(ms) {{
              now += ms;
            }},
            setSocketOpen(open) {{
              win.appState.socket.readyState = open ? 1 : 0;
            }},
            tickAll() {{
              for (const fn of Array.from(intervals.values())) fn();
            }},
            resolveBarrier() {{
              if (resolveBarrier) resolveBarrier();
            }},
            setTutorialLocked(locked) {{
              win.isNekoHomeTutorialInteractionLocked = () => locked;
            }},
            setYuiTakingOver(active) {{
              if (active) doc.body.classList.add('yui-taking-over');
              else doc.body.classList.remove('yui-taking-over');
            }},
            setFocused(active) {{
              focused = !!active;
              if (focused) {{
                win.dispatchEvent(new CustomEventLike('focus'));
              }} else {{
                win.dispatchEvent(new CustomEventLike('blur'));
              }}
            }},
            setVisibility(nextState) {{
              visibilityState = nextState === 'hidden' ? 'hidden' : 'visible';
              doc.visibilityState = visibilityState;
              doc.dispatchEvent(new CustomEventLike('visibilitychange'));
            }},
            setVisibleSelector(selector, active) {{
              if (!active) {{
                selectorNodes.delete(selector);
                return;
              }}
              selectorNodes.set(selector, [createNode()]);
            }},
            setAppState(patch) {{
              Object.assign(win.appState, patch || {{}});
            }},
            setMicStarting(active) {{
              win.isMicStarting = !!active;
            }},
            openAuxWindow(name) {{
              win._openedWindows[name] = {{ closed: false }};
            }},
            closeAuxWindow(name) {{
              if (!win._openedWindows[name]) {{
                win._openedWindows[name] = {{ closed: true }};
                return;
              }}
              win._openedWindows[name].closed = true;
            }},
            setScreenShareActive(active) {{
              if (active) {{
                screenButton.classList.add('active');
                win.appState.videoSenderInterval = 1;
              }} else {{
                screenButton.classList.remove('active');
                win.appState.videoSenderInterval = null;
              }}
            }},
            setBodyClass(name, active) {{
              if (active) doc.body.classList.add(name);
              else doc.body.classList.remove(name);
            }},
            flush() {{
              return Promise.resolve().then(() => Promise.resolve()).then(() => Promise.resolve());
            }}
          }};
        }}

        function assert(condition, message) {{
          if (!condition) {{
            throw new Error(message);
          }}
        }}

        (async () => {{
          const AUTO_GOODBYE_MS = 10 * 60 * 1000;
          const CAT2_MS = 15 * 60 * 1000;
          const CAT3_MS = 18 * 60 * 1000;
          const CAT2_DELTA_MS = CAT2_MS - AUTO_GOODBYE_MS;
          const CAT3_DELTA_MS = CAT3_MS - CAT2_MS;

          // Only the homepage should start, and only after the storage barrier resolves.
          const delayed = createHarness('/', {{ barrierResolved: false }});
          await delayed.flush();
          assert(delayed.win.nekoAutoGoodbye.getState().started === false, 'controller should wait for barrier');
          delayed.resolveBarrier();
          await delayed.flush();
          assert(delayed.win.nekoAutoGoodbye.getState().started === true, 'controller should start after barrier');

          // /chat should never start the controller.
          const chat = createHarness('/chat', {{ barrierResolved: true }});
          await chat.flush();
          assert(chat.win.nekoAutoGoodbye.getState().started === false, '/chat should not start controller');

          const namedCharacter = createHarness('/Miao', {{ barrierResolved: true }});
          await namedCharacter.flush();
          assert(namedCharacter.win.nekoAutoGoodbye.getState().started === true, 'named character route should start controller');

          const nestedPath = createHarness('/Miao/profile', {{ barrierResolved: true }});
          await nestedPath.flush();
          assert(nestedPath.win.nekoAutoGoodbye.getState().started === false, 'nested paths should not start controller');

          const assetLikePath = createHarness('/Miao.json', {{ barrierResolved: true }});
          await assetLikePath.flush();
          assert(assetLikePath.win.nekoAutoGoodbye.getState().started === false, 'asset-like paths should not start controller');

          // Priming should wait for websocket OPEN, then reset the timer baseline.
          const home = createHarness('/', {{ barrierResolved: true }});
          await home.flush();
          assert(home.win.nekoAutoGoodbye.getState().started === true, 'home controller should start');
          home.advance(6000);
          home.tickAll();
          assert(home.goodbyeEvents.length === 0, 'should not auto-goodbye before websocket open');
          home.setSocketOpen(true);
          home.tickAll();
          const primed = home.win.nekoAutoGoodbye.getState();
          assert(primed.infrastructurePrimed === true, 'controller should prime after websocket open');
          assert(primed.lastInteractionAt === 6000, 'priming should reset timer baseline');

          home.setSocketOpen(false);
          home.advance(AUTO_GOODBYE_MS);
          home.tickAll();
          assert(home.goodbyeEvents.length === 0, 'closed websocket should block auto-goodbye after priming');
          assert(home.win.nekoAutoGoodbye.getState().infrastructurePrimed === false, 'closed websocket should clear infrastructure priming');
          home.setSocketOpen(true);
          home.tickAll();
          assert(home.win.nekoAutoGoodbye.getState().infrastructurePrimed === true, 'reopened websocket should re-prime infrastructure');
          assert(home.win.nekoAutoGoodbye.getState().lastInteractionAt === 6000 + AUTO_GOODBYE_MS, 're-prime should reset timer baseline after reconnect');

          // Normal auto-goodbye path.
          home.advance(AUTO_GOODBYE_MS);
          home.tickAll();
          assert(home.goodbyeEvents.length === 1, 'should trigger exactly one auto-goodbye event');
          assert(home.goodbyeEvents[0].autoGoodbye === true, 'auto-goodbye detail should be preserved');
          assert(home.win.nekoAutoGoodbye.getState().visualTier === 'cat1', 'auto-goodbye should move to cat1');

          // CAT2/CAT3 context-menu scared demotion owns a real CAT1 countdown
          // restart; a plain visual assignment would bounce back on the next tick.
          const scaredDemotion = createHarness('/', {{ barrierResolved: true }});
          await scaredDemotion.flush();
          scaredDemotion.setSocketOpen(true);
          scaredDemotion.tickAll();
          scaredDemotion.advance(CAT3_MS);
          scaredDemotion.tickAll();
          scaredDemotion.tickAll();
          assert(scaredDemotion.win.nekoAutoGoodbye.getState().visualTier === 'cat3', 'scared demotion fixture reaches cat3');
          assert(scaredDemotion.win.nekoAutoGoodbye.demoteVisualTierToCat1(
            'cat-contextmenu-demotion', 'cat1-scared-action'
          ) === true, 'CAT3 context menu should demote to CAT1');
          assert(scaredDemotion.win.nekoAutoGoodbye.getState().visualTier === 'cat1', 'scared demotion reaches CAT1 immediately');
          scaredDemotion.tickAll();
          assert(scaredDemotion.win.nekoAutoGoodbye.getState().visualTier === 'cat1', 'next tick must not bounce back to CAT3');
          scaredDemotion.advance(CAT2_DELTA_MS);
          scaredDemotion.tickAll();
          assert(scaredDemotion.win.nekoAutoGoodbye.getState().visualTier === 'cat2', 'CAT1 countdown resumes the standard five-minute CAT2 boundary');

          // Electron can register the auto controller before the surface listener.
          // The auto latch must survive until the surface applies its manager flags.
          const deferredGoodbye = createHarness('/', {{
            barrierResolved: true,
            goodbyeListenerOrder: 'after-controller'
          }});
          await deferredGoodbye.flush();
          deferredGoodbye.setSocketOpen(true);
          deferredGoodbye.tickAll();
          deferredGoodbye.advance(AUTO_GOODBYE_MS);
          deferredGoodbye.tickAll();
          const beforeSurfaceGoodbyeApply = deferredGoodbye.win.nekoAutoGoodbye.getState();
          assert(deferredGoodbye.goodbyeEvents.length === 1, 'deferred surface should receive one auto-goodbye request');
          assert(beforeSurfaceGoodbyeApply.autoGoodbyeTriggered === true, 'surface listener order must not clear the auto latch');
          assert(beforeSurfaceGoodbyeApply.visualTier === 'cat1', 'surface listener order must not clear the auto tier');

          // A busy model-to-cat transition can reject the surface request. The
          // controller must roll back its latch and silent state so a later tick retries.
          const rejectedGoodbye = createHarness('/', {{
            barrierResolved: true,
            goodbyeListenerOrder: 'after-controller',
            applyGoodbyeImmediately: false
          }});
          await rejectedGoodbye.flush();
          rejectedGoodbye.setSocketOpen(true);
          rejectedGoodbye.tickAll();
          rejectedGoodbye.advance(AUTO_GOODBYE_MS);
          rejectedGoodbye.tickAll();
          const afterRejectedGoodbye = rejectedGoodbye.win.nekoAutoGoodbye.getState();
          assert(rejectedGoodbye.goodbyeEvents.length === 1, 'surface should receive the rejected auto-goodbye request');
          assert(afterRejectedGoodbye.autoGoodbyeTriggered === false, 'rejected surface request should clear the auto latch');
          assert(afterRejectedGoodbye.visualTier === 'none', 'rejected surface request should clear the speculative cat tier');
          const rejectedSilentStates = rejectedGoodbye.sentMessages.filter((message) => message && message.action === 'goodbye_state');
          assert(rejectedSilentStates.at(-1).active === false, 'rejected surface request should restore goodbye silence to inactive');
          rejectedGoodbye.advance(500);
          rejectedGoodbye.tickAll();
          assert(rejectedGoodbye.goodbyeEvents.length === 2, 'a later idle tick should retry after surface rejection');

          // Desktop can keep conversation/system blockers alive after the model is hidden;
          // those blockers must not freeze the goodbye cat in CAT1.
          home.setAppState({{ isRecording: true }});
          home.advance(CAT2_DELTA_MS);
          home.tickAll();
          assert(home.win.nekoAutoGoodbye.getState().visualTier === 'cat2', 'goodbye idle should progress to cat2 even while suppressed');
          home.advance(CAT3_DELTA_MS);
          home.tickAll();
          assert(home.win.nekoAutoGoodbye.getState().visualTier === 'cat3', 'goodbye idle should progress to cat3 even while suppressed');
          home.setAppState({{ isRecording: false }});

          // Generic pointer/touch suppression must not refresh the idle baseline.
          home.advance(10000);
          home.tickAll();
          assert(home.win.nekoAutoGoodbye.getState().visualTier === 'cat3', 'goodbye idle should progress to cat3');
          const cat3Baseline = home.win.nekoAutoGoodbye.getState().lastInteractionAt;
          let activeCatUserInteraction = null;
          home.win.addEventListener('neko:auto-goodbye:state-change', (event) => {{
            if (event.detail && event.detail.type === 'user-interaction') activeCatUserInteraction = event.detail;
          }});
          home.doc.dispatchEvent(new CustomEventLike('pointerdown'));
          home.tickAll();
          assert(home.win.nekoAutoGoodbye.getState().visualTier === 'cat3', 'pointerdown during goodbye should keep the current tier');
          assert(home.win.nekoAutoGoodbye.getState().lastInteractionAt === cat3Baseline, 'pointerdown during goodbye should not refresh idle baseline');
          assert(activeCatUserInteraction && activeCatUserInteraction.source === 'pointerdown', 'active cat should publish standard user activity for independent inactivity policies');
          assert(activeCatUserInteraction.preserveVisualTierCountdown === true, 'activity bridge must preserve the visual-tier countdown');
          home.setBodyClass('neko-model-dragging', true);
          home.tickAll();
          assert(home.win.nekoAutoGoodbye.getState().lastInteractionAt === cat3Baseline, 'drag suppression during goodbye should not refresh idle baseline');
          home.setBodyClass('neko-model-dragging', false);
          home.tickAll();
          assert(home.win.nekoAutoGoodbye.getState().visualTier === 'cat3', 'generic drag suppression release should keep the current tier');
          assert(home.win.nekoAutoGoodbye.getState().lastInteractionAt === cat3Baseline, 'generic drag suppression release should not refresh idle baseline');

          // Return-ball drag releases step the visual tier back without refreshing idle baseline.
          const dragEnd = () => home.win.dispatchEvent(new CustomEventLike('neko:return-ball-manual-move', {{
            detail: {{ reason: 'return-ball-drag-end', movedDistancePx: 24 }}
          }}));
          dragEnd();
          home.tickAll();
          assert(home.win.nekoAutoGoodbye.getState().visualTier === 'cat3', 'first CAT3 drag should keep CAT3');
          home.win.dispatchEvent(new CustomEventLike('neko:return-ball-manual-move', {{
            detail: {{ reason: 'return-ball-drag-end', movedDistancePx: 0, dragCancelled: true }}
          }}));
          home.tickAll();
          assert(home.win.nekoAutoGoodbye.getState().visualTier === 'cat3', 'cancelled CAT3 drag should not count toward drag demotion');
          dragEnd();
          home.tickAll();
          assert(home.win.nekoAutoGoodbye.getState().visualTier === 'cat2', 'second CAT3 drag should step back to CAT2');
          assert(home.win.nekoAutoGoodbye.getState().lastInteractionAt === cat3Baseline, 'CAT3 drag demotion should not refresh idle baseline');

          dragEnd();
          home.tickAll();
          assert(home.win.nekoAutoGoodbye.getState().visualTier === 'cat1', 'one CAT2 drag should step back to CAT1');
          assert(home.win.nekoAutoGoodbye.getState().lastInteractionAt === cat3Baseline, 'CAT2 drag demotion should not refresh idle baseline');

          home.advance(CAT2_DELTA_MS - 1);
          home.tickAll();
          assert(home.win.nekoAutoGoodbye.getState().visualTier === 'cat1', 'demoted CAT1 should not jump back to CAT2 before the full CAT1 phase length');
          home.advance(1);
          home.tickAll();
          assert(home.win.nekoAutoGoodbye.getState().visualTier === 'cat2', 'demoted CAT1 should progress to CAT2 after the full CAT1 phase length');
          home.advance(CAT3_DELTA_MS);
          home.tickAll();
          assert(home.win.nekoAutoGoodbye.getState().visualTier === 'cat3', 'demoted CAT2 should still progress to CAT3 after the normal CAT2 interval');

          // The legacy click alone and the commit boundary should preserve the visual state;
          // only completion clears the auto-goodbye cycle.
          home.win.dispatchEvent(new CustomEventLike('live2d-return-click'));
          const afterLegacyReturnClick = home.win.nekoAutoGoodbye.getState();
          assert(afterLegacyReturnClick.visualTier === 'cat3', 'legacy return click should not clear visual tier');
          assert(afterLegacyReturnClick.autoGoodbyeTriggered === true, 'legacy return click should not clear auto flag');
          home.win.dispatchEvent(new CustomEventLike('neko:cat-return-commit', {{
            detail: {{ source: 'live2d-return-click', hadCatCycle: true }}
          }}));
          const afterReturnCommit = home.win.nekoAutoGoodbye.getState();
          assert(afterReturnCommit.visualTier === 'cat3', 'return commit should preserve visual tier until completion');
          assert(afterReturnCommit.autoGoodbyeTriggered === true, 'return commit should preserve auto flag until completion');
          assert(afterReturnCommit.lastInteractionAt === home.now(), 'return commit should immediately refresh the idle baseline');
          home.win.dispatchEvent(new CustomEventLike('neko:cat-return-complete', {{
            detail: {{ source: 'live2d-return-click' }}
          }}));
          const returned = home.win.nekoAutoGoodbye.getState();
          assert(returned.visualTier === 'none', 'return should clear visual tier');
          assert(returned.autoGoodbyeTriggered === false, 'return should clear auto flag');

          // A manual goodbye has no auto latch to mask the return-settle race.
          // Commit must still prevent a new idle goodbye before completion.
          const manualReturnRace = createHarness('/', {{ barrierResolved: true }});
          await manualReturnRace.flush();
          manualReturnRace.setSocketOpen(true);
          manualReturnRace.tickAll();
          manualReturnRace.advance(AUTO_GOODBYE_MS + 1000);
          manualReturnRace.win.dispatchEvent(new CustomEventLike('live2d-goodbye-click', {{
            detail: {{ source: 'manual-goodbye' }}
          }}));
          manualReturnRace.win.dispatchEvent(new CustomEventLike('live2d-return-click'));
          manualReturnRace.win.dispatchEvent(new CustomEventLike('neko:cat-return-commit', {{
            detail: {{ source: 'live2d-return-click', hadCatCycle: true }}
          }}));
          manualReturnRace.advance(1500);
          manualReturnRace.tickAll();
          assert(manualReturnRace.goodbyeEvents.length === 1, 'return settle gap must not dispatch another goodbye');
          manualReturnRace.win.dispatchEvent(new CustomEventLike('neko:cat-return-complete', {{
            detail: {{ source: 'live2d-return-click' }}
          }}));

          // Running / queued tasks block; terminal tasks do not.
          const blocked = createHarness('/', {{ barrierResolved: true }});
          await blocked.flush();
          blocked.setSocketOpen(true);
          blocked.tickAll();
          blocked.win._agentTaskMap.set('task-1', {{ id: 'task-1', status: 'running' }});
          blocked.advance(AUTO_GOODBYE_MS);
          blocked.tickAll();
          assert(blocked.goodbyeEvents.length === 0, 'running task should block auto-goodbye');
          blocked.win._agentTaskMap.set('task-2', {{ id: 'task-2', status: 'queued' }});
          blocked.tickAll();
          assert(blocked.goodbyeEvents.length === 0, 'queued task should also block auto-goodbye');
          blocked.win._agentTaskMap.clear();
          blocked.win._agentTaskMap.set('task-3', {{ id: 'task-3', status: 'completed' }});
          blocked.tickAll();
          assert(blocked.goodbyeEvents.length === 0, 'clearing task blockers should not immediately auto-goodbye');
          blocked.advance(AUTO_GOODBYE_MS);
          blocked.tickAll();
          assert(blocked.goodbyeEvents.length === 1, 'terminal task should allow auto-goodbye after a fresh idle window');

          // Tutorial / Yui guards must suppress auto-goodbye while active.
          const guarded = createHarness('/', {{ barrierResolved: true }});
          await guarded.flush();
          guarded.setSocketOpen(true);
          guarded.tickAll();
          guarded.setTutorialLocked(true);
          guarded.advance(AUTO_GOODBYE_MS);
          guarded.tickAll();
          assert(guarded.goodbyeEvents.length === 0, 'tutorial lock should suppress auto-goodbye');
          guarded.setTutorialLocked(false);
          guarded.setYuiTakingOver(true);
          guarded.tickAll();
          assert(guarded.goodbyeEvents.length === 0, 'yui takeover should suppress auto-goodbye');
          guarded.setYuiTakingOver(false);
          guarded.tickAll();
          assert(guarded.goodbyeEvents.length === 0, 'guards clearing should not immediately trigger auto-goodbye');
          guarded.advance(AUTO_GOODBYE_MS);
          guarded.tickAll();
          assert(guarded.goodbyeEvents.length === 1, 'auto-goodbye should resume only after a fresh idle window');

          // Voice and user-content events should count as interaction and postpone timeout.
          const interaction = createHarness('/', {{ barrierResolved: true }});
          await interaction.flush();
          interaction.setSocketOpen(true);
          interaction.tickAll();
          interaction.advance(4000);
          interaction.win.dispatchEvent(new CustomEventLike('neko:voice-session-started'));
          interaction.advance(6000);
          interaction.tickAll();
          assert(interaction.goodbyeEvents.length === 0, 'voice start should hold conversation grace beyond the raw idle timeout');
          interaction.win.dispatchEvent(new CustomEventLike('neko:user-content-sent'));
          interaction.advance(6000);
          interaction.tickAll();
          assert(interaction.goodbyeEvents.length === 0, 'user content should keep the conversation guard active while waiting for a reply');
          interaction.advance(9000);
          interaction.tickAll();
          assert(interaction.goodbyeEvents.length === 0, 'conversation grace clearing should not immediately auto-goodbye');
          interaction.advance(AUTO_GOODBYE_MS);
          interaction.tickAll();
          assert(interaction.goodbyeEvents.length === 1, 'conversation grace should restart the idle countdown after it clears');

          // Conversation / system / auxiliary blockers should all be detected.
          const blockers = createHarness('/', {{ barrierResolved: true }});
          await blockers.flush();
          blockers.setSocketOpen(true);
          blockers.tickAll();
          blockers.setAppState({{ isRecording: true }});
          assert(blockers.win.nekoAutoGoodbye.hasActiveConversationState() === true, 'recording should activate conversation guard');
          assert(blockers.win.nekoAutoGoodbye.getIdleBlockReasons().includes('active-conversation'), 'recording should be an active-conversation blocker');
          blockers.setAppState({{ isRecording: false, voiceChatActive: true }});
          assert(blockers.win.nekoAutoGoodbye.hasActiveConversationState() === false, 'voice chat active alone should not activate the conversation guard');
          assert(!blockers.win.nekoAutoGoodbye.getIdleBlockReasons().includes('active-conversation'), 'voice chat active alone should not be an active-conversation blocker');
          blockers.setAppState({{ voiceChatActive: false, isTextSessionActive: true }});
          assert(blockers.win.nekoAutoGoodbye.hasActiveConversationState() === false, 'text session alone should not activate the conversation guard');
          assert(!blockers.win.nekoAutoGoodbye.getIdleBlockReasons().includes('active-conversation'), 'text session alone should not be an active-conversation blocker');
          blockers.setAppState({{ isTextSessionActive: false, voiceStartPending: true }});
          assert(blockers.win.nekoAutoGoodbye.hasActiveConversationState() === true, 'voice session startup should activate the conversation guard');
          assert(blockers.win.nekoAutoGoodbye.getIdleBlockReasons().includes('active-conversation'), 'voice session startup should be an active-conversation blocker');
          blockers.setAppState({{ voiceStartPending: false }});
          blockers.setAppState({{ isRecording: false, assistantTurnId: 'turn-1', assistantTurnCompletedId: null }});
          assert(blockers.win.nekoAutoGoodbye.hasActiveConversationState() === true, 'assistant turn should activate conversation guard');
          assert(blockers.win.nekoAutoGoodbye.getIdleBlockReasons().includes('active-conversation'), 'assistant turn should be an active-conversation blocker');
          blockers.setAppState({{ assistantTurnId: 'turn-1', assistantTurnCompletedId: null, assistantTurnSettledId: 'turn-1' }});
          assert(blockers.win.nekoAutoGoodbye.hasActiveConversationState() === false, 'cleanly settled voice turn should not activate conversation guard');
          assert(!blockers.win.nekoAutoGoodbye.getIdleBlockReasons().includes('active-conversation'), 'cleanly settled voice turn should not be an active-conversation blocker');
          blockers.setAppState({{ assistantTurnId: 'turn-2', assistantTurnCompletedId: null, assistantTurnSettledId: 'turn-1' }});
          assert(blockers.win.nekoAutoGoodbye.hasActiveConversationState() === true, 'a new turn after a settled one should still activate conversation guard');
          blockers.setAppState({{ assistantTurnId: null, assistantTurnCompletedId: null, assistantTurnSettledId: null }});
          blockers.setMicStarting(true);
          assert(blockers.win.nekoAutoGoodbye.hasActiveConversationState() === false, 'mic starting alone should not activate the conversation guard');
          assert(!blockers.win.nekoAutoGoodbye.getIdleBlockReasons().includes('active-conversation'), 'mic starting alone should not be an active-conversation blocker');
          blockers.setMicStarting(false);
          blockers.setScreenShareActive(true);
          assert(blockers.win.nekoAutoGoodbye.hasActiveSystemExecutionState() === true, 'manual screen share should activate system execution guard');
          assert(blockers.win.nekoAutoGoodbye.getIdleBlockReasons().includes('active-system'), 'manual screen share should be an active-system blocker');
          blockers.setScreenShareActive(false);
          blockers.openAuxWindow('plugin-dashboard');
          assert(!blockers.win.nekoAutoGoodbye.getIdleBlockReasons().includes('open-window'), 'idle should not be blocked by a static child window alone');
          blockers.setFocused(false);
          assert(!blockers.win.nekoAutoGoodbye.getIdleBlockReasons().includes('open-window'), 'a blurred child window alone should not block idle');
          blockers.setFocused(true);
          blockers.closeAuxWindow('plugin-dashboard');
          blockers.setBodyClass('neko-model-dragging', true);
          assert(blockers.win.nekoAutoGoodbye.getIdleBlockReasons().includes('dragging'), 'active dragging should block idle');
          blockers.setBodyClass('neko-model-dragging', false);

          // A read-only terminal cannot be interacted with: its own idle clock must
          // not put the character to sleep, and gaining control starts a fresh window.
          const readonlyTerminal = createHarness('/', {{ barrierResolved: true }});
          await readonlyTerminal.flush();
          readonlyTerminal.setSocketOpen(true);
          let terminalReadonly = true;
          readonlyTerminal.win.nekoTerminalControl = {{ isReadonly: () => terminalReadonly }};
          readonlyTerminal.tickAll();
          assert(readonlyTerminal.win.nekoAutoGoodbye.getIdleBlockReasons().includes('readonly-terminal'), 'a read-only terminal should block idle');
          readonlyTerminal.advance(AUTO_GOODBYE_MS * 2);
          readonlyTerminal.tickAll();
          assert(readonlyTerminal.goodbyeEvents.length === 0, 'a read-only terminal should never auto-goodbye');
          terminalReadonly = false;
          readonlyTerminal.tickAll();
          assert(!readonlyTerminal.win.nekoAutoGoodbye.getIdleBlockReasons().includes('readonly-terminal'), 'the controller should not be blocked');
          assert(readonlyTerminal.goodbyeEvents.length === 0, 'gaining control should not immediately auto-goodbye');
          readonlyTerminal.advance(AUTO_GOODBYE_MS);
          readonlyTerminal.tickAll();
          assert(readonlyTerminal.goodbyeEvents.length === 1, 'the controller should auto-goodbye after a fresh idle window');

          // Cross-window activity should refresh the idle timer without blocking forever.
          const crossWindow = createHarness('/', {{ barrierResolved: true }});
          await crossWindow.flush();
          crossWindow.setSocketOpen(true);
          crossWindow.tickAll();
          crossWindow.advance(4000);
          crossWindow.win.dispatchEvent(new CustomEventLike('neko:cross-window-user-activity', {{
            detail: {{ source: 'chat-pointerdown', kind: 'interaction' }}
          }}));
          crossWindow.advance(2000);
          crossWindow.tickAll();
          assert(crossWindow.goodbyeEvents.length === 0, 'cross-window interaction should refresh the idle timer');
          crossWindow.advance(AUTO_GOODBYE_MS - 2000);
          crossWindow.tickAll();
          assert(crossWindow.goodbyeEvents.length === 1, 'cross-window interaction should not block idle forever');

          const runtimePaused = createHarness('/', {{ barrierResolved: true }});
          await runtimePaused.flush();
          runtimePaused.setSocketOpen(true);
          runtimePaused.tickAll();
          runtimePaused.advance(4000);
          runtimePaused.setAppState({{ isRecording: true }});
          runtimePaused.tickAll();
          runtimePaused.advance(12000);
          runtimePaused.tickAll();
          assert(runtimePaused.goodbyeEvents.length === 0, 'recording should suppress auto-goodbye');
          runtimePaused.setAppState({{ isRecording: false }});
          runtimePaused.tickAll();
          assert(runtimePaused.goodbyeEvents.length === 0, 'recording ending should not immediately auto-goodbye');
          runtimePaused.advance(AUTO_GOODBYE_MS);
          runtimePaused.tickAll();
          assert(runtimePaused.goodbyeEvents.length === 1, 'recording suppression should restart the idle countdown');

          // Manual / existing goodbye events must still land on CAT1 without marking auto.
          const manual = createHarness('/', {{ barrierResolved: true }});
          await manual.flush();
          manual.setSocketOpen(true);
          manual.tickAll();
          manual.advance(15000);
          manual.win.dispatchEvent(new CustomEventLike('live2d-goodbye-click'));
          const manualState = manual.win.nekoAutoGoodbye.getState();
          assert(manualState.visualTier === 'cat1', 'manual goodbye should still resolve to cat1');
          assert(manualState.autoGoodbyeTriggered === false, 'manual goodbye should not set auto flag');
          assert(manualState.lastReason === 'manual-goodbye', 'manual goodbye should preserve manual reason');

          // Entering an active cat visit reuses the visual model-to-cat event,
          // but must not send the global goodbye signal that ends the visit.
          const catVisitEntry = createHarness('/', {{ barrierResolved: true }});
          await catVisitEntry.flush();
          catVisitEntry.setSocketOpen(true);
          catVisitEntry.tickAll();
          catVisitEntry.win.dispatchEvent(new CustomEventLike('live2d-goodbye-click', {{
            detail: {{ source: 'cat-visit-entry', reason: 'cat-visit-entry', visitCatEntry: true }}
          }}));
          const catVisitGoodbyes = catVisitEntry.sentMessages.filter(
            (message) => message && message.action === 'goodbye_state' && message.active === true
          );
          const catVisitState = catVisitEntry.win.nekoAutoGoodbye.getState();
          assert(catVisitEntry.goodbyeEvents.length === 1, 'cat visit should still enter the visual cat form');
          assert(catVisitGoodbyes.length === 0, 'cat visit entry must not signal a visit goodbye');
          assert(catVisitState.lastReason === 'cat-visit-entry', 'cat visit transition should remain distinguishable');

          // Fresh-page priming reconciles stale backend goodbye_silent: a model/pet window that is
          // not in goodbye sends goodbye_state:false once on first prime, clearing leftover silence
          // from a previous "请她离开" so greeting / proactive are not永久 suppressed after a reload.
          const reconcile = createHarness('/', {{ barrierResolved: true }});
          await reconcile.flush();
          assert(reconcile.sentMessages.length === 0, 'reconcile should not fire before websocket open');
          reconcile.setSocketOpen(true);
          reconcile.tickAll();
          const reconcileSends = reconcile.sentMessages.filter((m) => m && m.action === 'goodbye_state');
          assert(reconcileSends.length === 1, 'fresh prime should send exactly one goodbye_state reconcile');
          assert(reconcileSends[0].active === false, 'reconcile should clear stale goodbye silence');
          assert(reconcileSends[0].reason === 'fresh-connect-reconcile', 'reconcile should be tagged');
          // A subsequent same-session reconnect already has the in-memory state → no duplicate send.
          reconcile.setSocketOpen(false);
          reconcile.tickAll();
          reconcile.setSocketOpen(true);
          reconcile.tickAll();
          const reconcileSendsAfter = reconcile.sentMessages.filter((m) => m && m.action === 'goodbye_state');
          assert(reconcileSendsAfter.length === 1, 'reconnect with cached state should not re-send reconcile');

          // A window already in goodbye must NOT have its silence cleared by the prime reconcile.
          const stillGoodbye = createHarness('/', {{ barrierResolved: true }});
          await stillGoodbye.flush();
          stillGoodbye.win.dispatchEvent(new CustomEventLike('live2d-goodbye-click'));
          stillGoodbye.setSocketOpen(true);
          stillGoodbye.tickAll();
          const clearedWhileGoodbye = stillGoodbye.sentMessages.filter(
            (m) => m && m.action === 'goodbye_state' && m.active === false
          );
          assert(clearedWhileGoodbye.length === 0, 'prime must not clear silence while still in goodbye');

          console.log('app-auto-goodbye phase1 harness passed');
        }})().catch((error) => {{
          console.error(error && error.stack ? error.stack : error);
          process.exit(1);
        }});
        """
    )

    result = _run_node_harness(script)
    assert result.returncode == 0, (
        "node harness failed\n"
        f"stdout:\n{result.stdout}\n"
        f"stderr:\n{result.stderr}"
    )
    assert "app-auto-goodbye phase1 harness passed" in result.stdout


def test_app_auto_goodbye_only_injected_on_homepage():
    index_source = expand_init_domains(INDEX_TEMPLATE_PATH.read_text(encoding="utf-8"))
    chat_source = expand_init_domains(CHAT_TEMPLATE_PATH.read_text(encoding="utf-8"))

    assert 'data-init-domain="app-auto-goodbye"' in index_source
    assert 'data-init-domain="app-auto-goodbye"' not in chat_source


def test_pages_router_static_asset_version_tracks_app_auto_goodbye():
    assert PROJECT_ROOT / "static/dist/app-shell/neko-pet-shell.iife.js" in pages_router._YUI_GUIDE_ASSET_VERSION_PATHS


def test_app_interpage_relays_chat_idle_activity_to_homepage():
    source = read_js_parts(APP_INTERPAGE_PATH)

    assert "action: 'idle_activity'" in source
    assert "window.dispatchEvent(new CustomEvent('neko:cross-window-user-activity'" in source
    assert "function bindStandaloneChatIdleActivityRelay()" in source


def test_app_interpage_relays_idle_return_ball_state_to_chat_window():
    source = read_js_parts(APP_INTERPAGE_PATH)

    assert "case 'idle_return_ball_state':" in source
    assert "function dispatchIdleReturnBallState(detail" in source
    assert "new CustomEvent('neko:idle-return-ball-state'" in source


def test_goodbye_composer_hidden_syncs_to_chat_window():
    interpage_source = read_js_parts(APP_INTERPAGE_PATH)
    app_ui_source = read_js_parts(PROJECT_ROOT / "static" / "app" / "app-ui")
    standalone_block = interpage_source.split("function isStandaloneChatPage()", 1)[1].split(
        "function dispatchCrossWindowIdleActivity",
        1,
    )[0]
    goodbye_handler_block = interpage_source.split(
        "function handleGoodbyeChatComposerHiddenMessage(",
        1,
    )[1].split("function postGoodbyeChatComposerHiddenState", 1)[0]
    goodbye_read_block = interpage_source.split(
        "function readGoodbyeChatComposerHidden()",
        1,
    )[1].split("function applyGoodbyeChatComposerHidden", 1)[0]
    goodbye_filter_block = interpage_source.split(
        "function isGoodbyeChatComposerHiddenMessageForCurrentCharacter(",
        1,
    )[1].split("function handleGoodbyeChatComposerHiddenMessage", 1)[0]
    goodbye_request_block = interpage_source.split(
        "function requestGoodbyeChatComposerHiddenState(",
        1,
    )[1].split("function isGoodbyeChatComposerHiddenMessageForCurrentCharacter", 1)[0]
    goodbye_post_block = interpage_source.split(
        "function postGoodbyeChatComposerHiddenState(",
        1,
    )[1].split("function pruneVoiceConfigSwitchOps", 1)[0]
    goodbye_initial_request_block = interpage_source.split(
        "const postGoodbyeComposerRequest = function ()",
        1,
    )[1].split("postAvatarRequest();", 1)[0]

    assert "function applyGoodbyeChatComposerHidden(" in interpage_source
    assert "function getGoodbyeChatComposerHiddenElectronBridge()" in interpage_source
    assert "function postGoodbyeChatComposerHiddenElectron(" in interpage_source
    assert "function handleGoodbyeChatComposerHiddenMessage(" in interpage_source
    assert "function postGoodbyeChatComposerHiddenState(" in interpage_source
    assert "window.nekoElectronGoodbyeChatComposerHidden" in interpage_source
    assert "neko:electron-goodbye-chat-composer-hidden" in interpage_source
    assert "action: 'goodbye_chat_composer_hidden'" in interpage_source
    assert "case 'goodbye_chat_composer_hidden':" in interpage_source
    assert "case 'request_goodbye_chat_composer_hidden':" in interpage_source
    assert "pathname === '/chat_full'" in standalone_block
    assert "pathname === '/chat_full/'" in standalone_block
    assert (
        "typeof window.isNekoGoodbyeModeActive === 'function'\n"
        "                && window.isNekoGoodbyeModeActive()"
        in goodbye_read_block
    )
    assert "window.__nekoGoodbyeChatComposerHidden.hidden === true" in goodbye_read_block
    assert "window.__nekoGoodbyeSilentState && window.__nekoGoodbyeSilentState.active === true" in goodbye_read_block
    assert "if (!data || !data.lanlan_name) return false;" in goodbye_filter_block
    assert "return !!currentName && data.lanlan_name === currentName;" in goodbye_filter_block
    assert "const characterName = getCurrentCharacterName();" in goodbye_post_block
    assert "if (!characterName) return;" in goodbye_post_block
    assert "lanlan_name: characterName" in goodbye_post_block
    assert "window.appState && typeof window.appState.lanlan_name === 'string'" in interpage_source
    assert "const characterName = getCurrentCharacterName();" in goodbye_request_block
    assert "if (!characterName) return false;" in goodbye_request_block
    assert "reason: reason || 'request-goodbye-chat-composer-hidden'" in goodbye_request_block
    assert "lanlan_name: characterName" in goodbye_request_block
    assert "rt.requestGoodbyeChatComposerHiddenState('standalone-chat-state-request')" in goodbye_initial_request_block
    assert "GOODBYE_COMPOSER_REQUEST_RETRY_DELAYS_MS[goodbyeComposerRequestRetryIndex++]" in interpage_source
    assert "scheduleGoodbyeComposerRequest(0);" in interpage_source
    assert "if (rt.isStandaloneChatPage()) return true;" in goodbye_handler_block
    assert (
        "postGoodbyeChatComposerHiddenState(undefined, 'request-goodbye-chat-composer-hidden');"
        in goodbye_handler_block
    )
    assert (
        "rt.nekoBroadcastChannel\n"
        "            || rt.getGoodbyeChatComposerHiddenElectronBridge()"
        in interpage_source
    )
    assert "postGoodbyeChatComposerHiddenPayload({" in interpage_source
    assert "postGoodbyeComposerRequest();" in interpage_source
    # After config injection, resend only through postStandaloneChatStateRequests; do not add a separate once listener that duplicates requests.
    assert (
        "window.addEventListener('neko:config-injected', postGoodbyeComposerRequest"
        not in interpage_source
    )
    assert (
        "window.addEventListener('neko:config-injected', postAvatarRequest"
        not in interpage_source
    )
    assert (
        "rt.yuiGuideInterpageResources.addEventListener(window, 'neko:config-injected', postStandaloneChatStateRequests);"
        in interpage_source
    )
    assert (
        "rt.yuiGuideInterpageResources.addEventListener(window, 'neko:request-goodbye-chat-composer-hidden-state'"
        in interpage_source
    )
    assert "rt.yuiGuideInterpageResources.addEventListener(window, 'focus', function ()" in interpage_source
    assert (
        "rt.yuiGuideInterpageResources.addEventListener(document, 'visibilitychange', function ()"
        in interpage_source
    )
    assert (
        "rt.mod.postGoodbyeChatComposerHiddenElectron = rt.postGoodbyeChatComposerHiddenElectron;"
        in interpage_source
    )
    assert (
        "rt.mod.handleGoodbyeChatComposerHiddenMessage = rt.handleGoodbyeChatComposerHiddenMessage;"
        in interpage_source
    )
    assert "rt.mod.postGoodbyeChatComposerHiddenState = rt.postGoodbyeChatComposerHiddenState;" in interpage_source
    assert "rt.mod.requestGoodbyeChatComposerHiddenState = rt.requestGoodbyeChatComposerHiddenState;" in interpage_source
    assert "window.postGoodbyeChatComposerHiddenState = rt.postGoodbyeChatComposerHiddenState;" in interpage_source
    assert "window.requestGoodbyeChatComposerHiddenState = rt.requestGoodbyeChatComposerHiddenState;" in interpage_source
    assert "postGoodbyeChatComposerHiddenState(true, 'live2d-goodbye-click')" in app_ui_source
    assert "postGoodbyeChatComposerHiddenState(false, 'return-complete')" in app_ui_source


def test_app_interpage_initializes_goodbye_bridge_exports_with_tutorial_bridge_fallback():
    script = textwrap.dedent(
        """
        const fs = require('node:fs');
        const path = require('node:path');
        const vm = require('node:vm');
        const { stripTypeScriptTypes } = require('node:module');
        const repoRoot = __PROJECT_ROOT__;
        const manifest = JSON.parse(
          fs.readFileSync(path.join(repoRoot, 'frontend', 'app-shell', 'domain-sources.json'), 'utf8')
        );
        const sourcePaths = manifest.directories['static/app/app-interpage'].sources.map((rel) => path.join(repoRoot, rel));
        const source = sourcePaths
          .map((filePath) => {
            let js = stripTypeScriptTypes(fs.readFileSync(filePath, 'utf8'), { mode: 'strip' });
            js = js.replace(/^\\s*import\\s+[\\s\\S]*?\\s+from\\s+['"][^'"]+['"];?/gm, '');
            js = js.replace(/^\\s*export\\s+(?=(?:async\\s+)?function\\b|const\\b|let\\b|var\\b)/gm, '');
            return js;
          })
          .join('\\n') + '\\ninitInterpageDomain();';
        const listeners = {};
        const storage = {
          getItem() { return null; },
          setItem() {},
          removeItem() {}
        };
        const quietConsole = {
          log() {},
          warn() {},
          error() {}
        };
        const windowStub = {
          appState: { lanlan_name: 'Yui' },
          appConst: {},
          lanlan_config: { lanlan_name: 'Yui' },
          location: { origin: 'http://localhost', pathname: '/chat' },
          addEventListener(type, handler) { (listeners[type] ||= []).push(handler); },
          removeEventListener() {},
          dispatchEvent() {},
          setTimeout,
          clearTimeout,
          setInterval,
          clearInterval,
          localStorage: storage,
          console: quietConsole
        };
        windowStub.window = windowStub;

        const documentStub = {
          hidden: false,
          body: { classList: { toggle() {}, add() {}, remove() {}, contains() { return false; } } },
          head: { appendChild() {} },
          documentElement: { appendChild() {} },
          createElement() {
            return {
              hidden: false,
              style: {},
              classList: { add() {}, remove() {} },
              setAttribute() {},
              appendChild() {}
            };
          },
          getElementById() { return null; },
          querySelector() { return null; },
          querySelectorAll() { return []; },
          addEventListener(type, handler) { (listeners[`document:${type}`] ||= []).push(handler); },
          removeEventListener() {}
        };

        class CustomEvent {
          constructor(type, init) {
            this.type = type;
            this.detail = init && init.detail;
          }
        }
        class BroadcastChannel {
          constructor(name) { this.name = name; }
          postMessage() {}
          close() {}
        }

        const context = {
          window: windowStub,
          document: documentStub,
          localStorage: storage,
          console: quietConsole,
          setTimeout,
          clearTimeout,
          setInterval,
          clearInterval,
          CustomEvent,
          BroadcastChannel,
          URL,
          location: windowStub.location
        };

        try {
          vm.runInNewContext(source, context, { filename: 'static/app/app-interpage' });
        } catch (error) {
          console.error(error && (error.stack || error.message) || error);
          process.exit(1);
        }

        if (!windowStub.appInterpage || typeof windowStub.postGoodbyeChatComposerHiddenState !== 'function') {
          process.exit(2);
        }
        windowStub.postGoodbyeChatComposerHiddenState(true, 'harness-goodbye');
        if (!windowStub.__nekoGoodbyeChatComposerHidden || windowStub.__nekoGoodbyeChatComposerHidden.hidden !== true) {
          process.exit(3);
        }
        """
    ).replace("__PROJECT_ROOT__", json.dumps(str(PROJECT_ROOT)))

    result = _run_node_harness(script)
    assert result.returncode == 0, result.stderr + result.stdout


def test_app_interpage_relays_idle_chat_minimized_state_to_pet_window():
    source = read_js_parts(APP_INTERPAGE_PATH)

    assert "case 'idle_chat_minimized_state':" in source
    assert "function dispatchIdleChatMinimizedState(detail" in source
    assert "new CustomEvent('neko:idle-chat-minimized-state'" in source
    assert "postInterpageMessage(Object.assign({" in source
    assert "function isHighVolumeBroadcastChannelAction(action" in source
    assert "action === 'idle_chat_minimized_state'" in source
    assert "if (!rt.isHighVolumeBroadcastChannelAction(message.action))" in source


def test_app_interpage_relays_idle_chat_pair_move_bounds_to_chat_window():
    source = read_js_parts(APP_INTERPAGE_PATH)

    assert "case 'idle_chat_pair_move_bounds':" in source
    assert "function dispatchIdleChatPairMoveBounds(detail" in source
    assert "new CustomEvent('neko:idle-chat-pair-move-bounds'" in source


def test_app_auto_goodbye_visual_tiers_progress_without_retriggering_goodbye():
    script = textwrap.dedent(
        f"""
        const fs = require('node:fs');
        const vm = require('node:vm');

        const source = require(process.cwd() + "/tests/helpers/flat-domain-source.cjs").flatDomainScript({json.dumps(str(APP_AUTO_GOODBYE_PATH))});

        class EventTargetLike {{
          constructor() {{
            this.listeners = new Map();
          }}
          addEventListener(type, handler) {{
            if (!this.listeners.has(type)) this.listeners.set(type, []);
            this.listeners.get(type).push(handler);
          }}
          dispatchEvent(event) {{
            event.target = this;
            const handlers = this.listeners.get(event.type) || [];
            for (const handler of handlers.slice()) {{
              handler.call(this, event);
            }}
            return true;
          }}
        }}

        class CustomEventLike {{
          constructor(type, init = {{}}) {{
            this.type = type;
            this.detail = init.detail;
          }}
        }}

        let now = 0;
        let nextIntervalId = 1;
        const intervals = new Map();
        const goodbyeEvents = [];
        const win = new EventTargetLike();
        const doc = new EventTargetLike();

        function createNode() {{
          return {{
            hidden: false,
            style: {{ display: 'block', visibility: 'visible', opacity: '1' }},
            classList: {{
              contains() {{ return false; }},
              add() {{}},
              remove() {{}},
            }},
            getBoundingClientRect() {{
              return {{ width: 32, height: 32 }};
            }},
          }};
        }}

        const resetSessionButton = createNode();
        resetSessionButton.id = 'resetSessionButton';
        const screenButton = createNode();
        screenButton.id = 'screenButton';

        doc.body = createNode();
        doc.readyState = 'complete';
        doc.getElementById = (id) => {{
          if (id === 'resetSessionButton') return resetSessionButton;
          if (id === 'screenButton') return screenButton;
          return null;
        }};
        doc.querySelectorAll = () => [];
        doc.addEventListener = EventTargetLike.prototype.addEventListener.bind(doc);
        doc.dispatchEvent = EventTargetLike.prototype.dispatchEvent.bind(doc);

        win.document = doc;
        win.location = {{ pathname: '/' }};
        win.appConst = {{}};
        win.appState = {{ socket: {{ readyState: 1 }} }};
        win.live2dManager = {{ _goodbyeClicked: false }};
        win.vrmManager = {{ _goodbyeClicked: false }};
        win.mmdManager = {{ _goodbyeClicked: false }};
        win._agentTaskMap = new Map();
        win.waitForStorageLocationStartupBarrier = () => Promise.resolve();
        win.setInterval = (fn) => {{
          const id = nextIntervalId++;
          intervals.set(id, fn);
          return id;
        }};
        win.clearInterval = (id) => intervals.delete(id);
        win.dispatchEvent = EventTargetLike.prototype.dispatchEvent.bind(win);
        win.addEventListener = EventTargetLike.prototype.addEventListener.bind(win);
        win.removeEventListener = () => {{}};
        win.getComputedStyle = (node) => node.style;

        win.addEventListener('live2d-goodbye-click', (event) => {{
          win.live2dManager._goodbyeClicked = true;
          win.vrmManager._goodbyeClicked = true;
          win.mmdManager._goodbyeClicked = true;
          goodbyeEvents.push(event.detail || {{}});
        }});

        const context = {{
          window: win,
          document: doc,
          console,
          CustomEvent: CustomEventLike,
          WebSocket: {{ OPEN: 1 }},
          Date: {{ now: () => now }},
          Math,
          Promise,
          Map,
          Set,
        }};

        vm.createContext(context);
        vm.runInContext(source, context);

        function tickAll() {{
          for (const fn of Array.from(intervals.values())) fn();
        }}

        function flush() {{
          return Promise.resolve().then(() => Promise.resolve()).then(() => Promise.resolve());
        }}

        function assert(condition, message) {{
          if (!condition) throw new Error(message);
        }}

        (async () => {{
          const AUTO_GOODBYE_MS = 10 * 60 * 1000;
          const CAT2_MS = 15 * 60 * 1000;
          const CAT3_MS = 18 * 60 * 1000;

          await flush();
          assert(win.nekoAutoGoodbye.getState().started === true, 'controller should start after barrier resolves');

          tickAll();
          assert(win.nekoAutoGoodbye.getState().visualTier === 'none', 'initial tier should be none');

          now += AUTO_GOODBYE_MS;
          tickAll();
          assert(goodbyeEvents.length === 1, 'cat1 entry should dispatch goodbye once');
          assert(win.nekoAutoGoodbye.getState().visualTier === 'cat1', '10min should enter cat1');

          now += CAT2_MS - AUTO_GOODBYE_MS;
          tickAll();
          assert(goodbyeEvents.length === 1, 'cat2 transition should not dispatch goodbye again');
          assert(win.nekoAutoGoodbye.getState().visualTier === 'cat2', '15min should transition to cat2');

          now += CAT3_MS - CAT2_MS;
          tickAll();
          assert(goodbyeEvents.length === 1, 'cat3 transition should not dispatch goodbye again');
          assert(win.nekoAutoGoodbye.getState().visualTier === 'cat3', '18min should transition to cat3');

          console.log('app-auto-goodbye phase3 visual tiers passed');
        }})().catch((error) => {{
          console.error(error && error.stack ? error.stack : error);
          process.exit(1);
        }});
        """
    )

    result = _run_node_harness(script)
    assert result.returncode == 0, (
        "node harness failed\n"
        f"stdout:\n{result.stdout}\n"
        f"stderr:\n{result.stderr}"
    )
    assert "app-auto-goodbye phase3 visual tiers passed" in result.stdout


def test_auto_goodbye_phase5_regression_boundaries():
    """Keep cross-file negative, cat-playground drag bridge, return-click, and auto-goodbye gating guards from the retired phase5 boundary suite."""
    from tests.static_app_parts import read_path_or_parts

    root = PROJECT_ROOT
    auto_goodbye = read_path_or_parts(root / "static" / "app" / "app-auto-goodbye.js")
    app_buttons = read_path_or_parts(root / "static" / "app" / "app-buttons.js")
    app_ui = read_path_or_parts(root / "static" / "app" / "app-ui")
    avatar_ui = read_path_or_parts(root / "static" / "avatar" / "avatar-ui-buttons")
    interpage = read_path_or_parts(root / "static" / "app" / "app-interpage")
    react_chat = read_path_or_parts(root / "static" / "app" / "app-react-chat-window")

    # Manual goodbye keeps backend silence synchronization contract.
    for token in (
        "window.isNekoGoodbyeModeActive()",
        "action: 'end_session'",
        "goodbye_active: !!isGoodbyeMode",
        "action: 'goodbye_state'",
        "reason: 'return-session'",
    ):
        assert token in app_buttons

    # Return ball bridge never clicks legacy returnSessionButton or triggers start_session.
    assert "action: 'idle_return_ball_state'" in app_ui
    assert "returnSessionButton.click()" not in app_ui
    assert "start_session" not in app_ui

    # The native return-ball drag must stay off while the cat playground is active or pending.
    bridge_start = app_ui.index("function isIdleCat1PlaygroundActiveForReturnBallDesktopBridge()")
    bridge_end = app_ui.index("function canPostIdleReturnBallDesktopState()", bridge_start)
    bridge_block = app_ui[bridge_start:bridge_end]
    assert "__nekoIdleCat1PlaygroundDropState" in bridge_block
    assert "btn.__nekoIdleCat1PlaygroundPendingEntry" in bridge_block
    assert "if (rt.isIdleCat1PlaygroundActiveForReturnBallDesktopBridge()) return;" in app_ui

    # Clicking the cat must dispatch the return event on both paths, or it never turns back.
    assert "window.dispatchEvent(new CustomEvent(`${match[1]}-return-click`" in app_ui
    return_click_start = avatar_ui.index("function _dispatchNekoIdleReturnClickFromButton(")
    return_click_end = avatar_ui.index("function _guardNekoVisitCatReturn(", return_click_start)
    return_click_block = avatar_ui[return_click_start:return_click_end]
    assert "new CustomEvent(`${prefix}-return-click`" in return_click_block
    assert "window.dispatchEvent(event);" in return_click_block

    # Queued tasks and the tutorial takeover class block auto-goodbye; the silent state keeps its pending flag.
    assert "status === 'queued'" in auto_goodbye
    assert "body.classList.contains('yui-taking-over')" in auto_goodbye
    assert "pending: !!pending" in auto_goodbye

    # Auto-goodbye only syncs silence without running departure side effects.
    for forbidden in (
        "end_session",
        "stopProactiveChatSchedule",
        "syncVoiceChatComposerHidden",
        "stopProactiveVisionDuringSpeech",
        "resetSessionButton.click",
        "resetSessionButton.addEventListener",
    ):
        assert forbidden not in auto_goodbye

    # No new code references start_session, returnSessionButton, or legacy #chat-container.
    for name, source in (
        ("app-auto-goodbye", auto_goodbye),
        ("avatar-ui-buttons", avatar_ui),
        ("app-interpage", interpage),
        ("app-react-chat-window", react_chat),
    ):
        assert "start_session" not in source, f"{name} references start_session"
        assert "returnSessionButton" not in source, f"{name} references returnSessionButton"
        legacy_lines = [
            line
            for line in source.splitlines()
            if "chat-container" in line
            and "react-chat-window" not in line.lower()
            and not line.strip().startswith("//")
        ]
        assert not legacy_lines, f"{name} references #chat-container: {legacy_lines}"

    # No special exemption for deferred reminder tasks inside auto-goodbye.
    compact = "".join(auto_goodbye.split()).lower()
    assert "deferred" not in auto_goodbye
    assert "if(task.type==='reminder')" not in compact
    assert 'if(task.type==="reminder")' not in compact
    assert "if(task.type=='reminder')" not in compact
    assert 'if(task.type=="reminder")' not in compact
    assert "case'reminder'" not in compact
    assert 'case"reminder"' not in compact
