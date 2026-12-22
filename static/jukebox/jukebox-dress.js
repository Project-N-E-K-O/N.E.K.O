/**
 * 点歌台外壳的整理：提示收成一条能展开的、歌单上面带数目和排序锁、底部多一块「正在播放」（封套和唱片）；管理面板的按钮和上传条。
 * 桌面端的独立窗口（templates/jukebox.html、jukebox_manager.html）和首页里直接打开的点歌台（shell.js、manager.js）共用，
 * 样子在 static/css/jukebox_window.css、jukebox_manager.css。只动外壳的 DOM，不碰播放逻辑。
 */
(function() {
  'use strict';

  var view = null;

  // 「正在播放」的封面。歌没有封面图，按歌定一款贴纸，同一首歌每次都是同一款；没选歌时是戴耳机的猫。
  // 款式按下标取，别给这张表排序，也别在中间插：会让已有的歌换封面
  var IDLE_COVER = 'cat-headphones';
  var COVERS = [
      'music-note', 'cloud-moon', 'sakura-blossom', 'tail-star', 'heart-wings', 'crescent-lantern', 'paper-plane', 'cat-bell',
      'sleepy-cat', 'sunny-umbrella', 'yarn-ball', 'strawberry-cake', 'four-leaf-clover', 'cat-teacup', 'envelope-heart', 'fish-cookie'
  ];

  function coverFor(song) {
      if (!song) return IDLE_COVER;
      var key = String(song.id || song.name || '');
      var hash = 0;
      for (var i = 0; i < key.length; i += 1) hash = (hash * 31 + key.charCodeAt(i)) >>> 0;
      return COVERS[hash % COVERS.length];
  }

  // 唱片：晴窗是实心剪纸（纹路真的挖空），星辉是细线。颜色的类名和贴纸同一套（neko-ui.css 的「贴纸」一节），
  // 所以外面借 .nk-sticker 这个壳
  var RECORD_HTML =
      '<span class="jukebox-record"><span class="nk-sticker jukebox-record-art">' +
      '<svg class="nk-sticker__svg nk-sticker__day" viewBox="0 0 92 92" focusable="false">' +
          '<defs><mask id="jukebox-record-cut" maskUnits="userSpaceOnUse" x="0" y="0" width="92" height="92">' +
              '<rect width="92" height="92" fill="white"/>' +
              '<g fill="none" stroke="black" stroke-width="2.2" stroke-linecap="round">' +
                  '<circle cx="46" cy="46" r="36" stroke-dasharray="78 20 46 22 40 20.2"/>' +
                  '<circle cx="46" cy="46" r="27.5" stroke-dasharray="52 18 60 42.8"/></g>' +
              '<circle cx="46" cy="46" r="2.6" fill="black"/></mask></defs>' +
          '<circle class="pc-s pc-soft" cx="48.6" cy="48.6" r="43"/>' +
          '<g mask="url(#jukebox-record-cut)"><circle class="pc-p" cx="46" cy="46" r="43"/><circle class="pc-s" cx="46" cy="46" r="15"/>' +
          '<path class="pc-b" d="M46 32.6Q46.85 36.75 51 37.6Q46.85 38.45 46 42.6Q45.15 38.45 41 37.6Q45.15 36.75 46 32.6Z"/></g></svg>' +
      '<svg class="nk-sticker__svg nk-sticker__night" viewBox="0 0 92 92" fill="none" focusable="false">' +
          '<circle class="m-l" cx="46" cy="46" r="43"/>' +
          '<circle class="m-f" cx="46" cy="46" r="36" stroke-dasharray="78 20 46 22 40 20.2"/>' +
          '<circle class="m-f" cx="46" cy="46" r="27.5" stroke-dasharray="52 18 60 42.8"/>' +
          '<circle class="m-a" cx="46" cy="46" r="15"/>' +
          '<path class="m-sb" d="M46 33Q46.78 36.82 50.6 37.6Q46.78 38.38 46 42.2Q45.22 38.38 41.4 37.6Q45.22 36.82 46 33Z"/>' +
          '<circle class="m-e" cx="46" cy="46" r="2"/><path class="m-bs" d="M26.3 38.8A21 21 0 0 1 38.8 26.3"/></svg>' +
      '</span></span>';

  // 封套要多占 27px 高、右栏要放得下一排按钮：按这块面板自己的大小决定，放不下就照原来的排法。
  // 用脚本量、不用尺寸容器：播放时这一列每 250ms 重排一次，尺寸容器里的动画会跟着从头重播
  var SLEEVE_MIN_WIDTH = 424;
  var SLEEVE_MIN_HEIGHT = 521;
  var SLEEVE_MIN_HEIGHT_CALIBRATING = 660;

  // 面板比这窄，状态胶囊就挪到标题下面一行。按面板宽度定，不按字的长短：各语言在同一个宽度变，
  // 开始播放、报错时标题栏也不会忽高忽矮。桌面窗口多一颗置顶钮，它占的宽度另加
  var STACK_WIDTH = 440;
  // 状态留在标题旁边时，至少给它这么宽，不够就把标题缩小一号
  var STATUS_MIN_ROOM = 96;

  function hookJukebox(jukebox) {
      if (!jukebox || jukebox._stellarHooked) return;
      jukebox._stellarHooked = true;
      function after(names, run) {
          names.forEach(function(name) {
              var original = jukebox[name];
              if (typeof original !== 'function') return;
              jukebox[name] = function() {
                  var result = original.apply(this, arguments);
                  if (view) run(view);
                  return result;
              };
          });
      }
      after(['updatePlayingStatus', 'updatePausedStatus', 'updateStoppedStatus'], function(v) { v.clearError(); v.nowPlaying(); });
      after(['renderList', 'updateSongSortLockControls'], function(v) { v.nowPlaying(); });
      after(['_updateProgressDisplay', '_updateProgressDisplayFromSlider'], function(v) { v.progress(); });
      after(['initVolumeSlider', 'toggleMute', 'updateVolumeDisplay', 'updateSpeakerIcon'], function(v) { v.volume(); });
      after(['refreshLocale'], function(v) { v.notice(); v.nowPlaying(); v.header(); });
      after(['showError'], function(v) {
          var status = document.getElementById('jukebox-status-text');
          if (!status) return;
          status.style.color = '';
          status.classList.add('is-error');
          v.statusTip();
      });
  }

  function apply(container) {
      if (!container || container.dataset.stellarEnhanced === 'true') return;
      container.dataset.stellarEnhanced = 'true';

      var header = container.querySelector('.jukebox-header');
      if (header) {
          header.classList.add('nk-titlebar');
      }

      var headerLeft = container.querySelector('.jukebox-header-left');
      var titleEl = headerLeft && headerLeft.querySelector('h3');
      var headerStatus = headerLeft && headerLeft.querySelector('.jukebox-status-text');
      var headerButtons = container.querySelector('.jukebox-header-buttons');

      function statusClipped() {
          return headerStatus.scrollWidth > headerStatus.clientWidth;
      }

      function statusRoom() {
          return headerLeft.clientWidth - titleEl.offsetWidth - (parseFloat(getComputedStyle(headerLeft).columnGap) || 0);
      }

      function syncHeaderRoom() {
          if (!header || !titleEl || !headerStatus || !headerButtons) return;
          // 「减弱动态效果」下每个属性都带一段极短的过渡，刚换完类名量到的还是起点的值：量的时候先关掉
          header.classList.add('is-measuring');
          header.classList.remove('is-stacked', 'is-narrow', 'is-tight');
          var pin = headerButtons.querySelector('.jukebox-pin');
          var pinWidth = pin && pin.offsetWidth ? pin.offsetWidth + (parseFloat(getComputedStyle(headerButtons).columnGap) || 0) : 0;
          var stacked = container.offsetWidth - pinWidth < STACK_WIDTH;
          header.classList.toggle('is-stacked', stacked);
          if (stacked ? buttonsClipped() : statusRoom() < STATUS_MIN_ROOM) header.classList.add('is-narrow');
          var tight = stacked && buttonsClipped();
          header.classList.toggle('is-tight', tight);
          void header.offsetWidth;   // 先按定下来的样子排一遍，放开过渡时就没有东西可过渡
          header.classList.remove('is-measuring');
          syncSettingsName(tight);
      }

      function buttonsClipped() {
          return headerButtons.scrollWidth > headerButtons.clientWidth;
      }

      // 字写在按钮上时不弹提示（说的是同一句）；只剩图标了，提示就是那几个字
      function syncSettingsName(iconOnly) {
          var button = header.querySelector('.jukebox-settings');
          var label = button && button.querySelector('.jukebox-settings-label');
          if (!label) return;
          var name = iconOnly ? label.textContent.trim() : '';
          if (button.dataset.tooltip === name) return;
          button.dataset.tooltip = name;
          if (window.Jukebox && typeof window.Jukebox.refreshTooltip === 'function') {
              window.Jukebox.refreshTooltip(button);
          }
      }

      if (headerStatus && window.Jukebox && typeof window.Jukebox.showTooltip === 'function') {
          headerStatus.addEventListener('mouseenter', function() {
              // 放不下的自己会滚着露出来（neko-ui.js 的悬停滚动）；报错要紧，另弹一份整句的提示
              if (headerStatus.classList.contains('is-error') && statusClipped()) window.Jukebox.showTooltip(headerStatus, function() { return headerStatus.textContent.trim(); });
          });
          headerStatus.addEventListener('mouseleave', function() { window.Jukebox.hideTooltip(); });
      }

      // 鼠标一直停在上面时状态又变了：提示跟着换成新的一句，不再是放不下的报错就收起
      function syncStatusTip() {
          var J = window.Jukebox;
          if (!headerStatus || !J || !J.State || J.State.tooltipTarget !== headerStatus) return;
          if (headerStatus.classList.contains('is-error') && statusClipped()) J.refreshTooltip(headerStatus);
          else J.hideTooltip();
      }

      var settingsBtn = container.querySelector('.jukebox-settings');
      if (settingsBtn) {
          settingsBtn.classList.add('nk-btn', 'nk-btn--ghost', 'nk-btn--sm');
          // 图标由 shell.js 用登记表 sliders 画好了，这里不再另盖一份
      }

      // 最小化、关闭两颗窗口钮的图标由 shell.js 用登记表 win-min / x 画好了，这里不再另盖一份

      function syncNoticePreview() {
          var previewEl = container.querySelector('.jukebox-notice-preview');
          if (!previewEl) return;
          var noticeItems = container.querySelectorAll('.jukebox-notice .jukebox-notice-text');
          var firstItem = noticeItems[0] || null;
          var rawText = firstItem ? firstItem.textContent : '';
          if (typeof window.t === 'function') {
              var localizedDance = window.t('Jukebox.noticeDance', '');
              if (localizedDance && localizedDance !== 'Jukebox.noticeDance') {
                  rawText = localizedDance;
                  if (firstItem) firstItem.textContent = localizedDance;
              }
              if (noticeItems[1]) {
                  var localizedMusic = window.t('Jukebox.noticeMusic', '');
                  if (localizedMusic && localizedMusic !== 'Jukebox.noticeMusic') {
                      noticeItems[1].textContent = localizedMusic;
                  }
              }
          }
          var previewText = String(rawText || '').trim();
          previewEl.textContent = previewText || (typeof window.t === 'function' ? window.t('Jukebox.ready', '准备就绪') : '准备就绪');
      }

      // Anti-flat: fold multi-line notice block behind a compact default-closed <details> strip.
      var notice = container.querySelector('.jukebox-notice');
      if (notice && notice.parentNode && !notice.closest('.jukebox-notice-disclosure')) {
          var details = document.createElement('details');
          details.className = 'jukebox-notice-disclosure';
          var summary = document.createElement('summary');
          summary.className = 'jukebox-notice-summary';
          var dot = document.createElement('span');
          dot.className = 'jukebox-notice-dot';
          dot.setAttribute('aria-hidden', 'true');
          var preview = document.createElement('span');
          preview.className = 'jukebox-notice-preview';
          summary.appendChild(dot);
          summary.appendChild(preview);
          if (window.NekoIcons && typeof window.NekoIcons.create === 'function') {
              summary.appendChild(window.NekoIcons.create('chev-down', { className: 'jukebox-notice-caret nk-icon--xs' }));
          }
          notice.parentNode.insertBefore(details, notice);
          details.appendChild(summary);
          details.appendChild(notice);
          syncNoticePreview();
      }

      // Upgrade playlist card header: move sort-lock out of the sequence column into a clear labeled toolbar control.
      var contentEl = container.querySelector('.jukebox-content');
      var tableEl = contentEl && contentEl.querySelector('.jukebox-table');
      var sortLockBtn = container.querySelector('.jukebox-sort-lock-btn');
      var listCountEl = null;
      if (contentEl && tableEl && !contentEl.querySelector('.jukebox-list-toolbar')) {
          var toolbar = document.createElement('div');
          toolbar.className = 'jukebox-list-toolbar';

          var titleGroup = document.createElement('div');
          titleGroup.className = 'jukebox-list-toolbar-title';
          var labelEl = document.createElement('span');
          labelEl.className = 'jukebox-list-toolbar-label';
          labelEl.setAttribute('data-i18n', 'Jukebox.songs');
          labelEl.textContent = typeof window.t === 'function' ? window.t('Jukebox.songs', '歌曲') : '歌曲';
          listCountEl = document.createElement('span');
          listCountEl.className = 'jukebox-list-toolbar-count';
          listCountEl.id = 'jukebox-list-count';
          listCountEl.textContent = '0';
          titleGroup.appendChild(labelEl);
          titleGroup.appendChild(listCountEl);
          toolbar.appendChild(titleGroup);

          if (sortLockBtn) {
              toolbar.appendChild(sortLockBtn);
          }

          var scrollWrap = document.createElement('div');
          scrollWrap.className = 'jukebox-table-scroll';
          contentEl.insertBefore(toolbar, tableEl);
          contentEl.insertBefore(scrollWrap, tableEl);
          scrollWrap.appendChild(tableEl);
      } else {
          listCountEl = container.querySelector('#jukebox-list-count');
      }

      function syncSortLockButton() {
          var btn = container.querySelector('.jukebox-sort-lock-btn');
          if (!btn) return;
          var unlocked = Boolean(window.Jukebox && typeof window.Jukebox.isSongSortUnlocked === 'function' && window.Jukebox.isSongSortUnlocked());
          var labelText = (window.Jukebox && typeof window.Jukebox.getSongSortLockLabel === 'function')
              ? window.Jukebox.getSongSortLockLabel()
              : (unlocked ? '锁定歌曲排序' : '解锁歌曲排序');
          var tooltipText = (window.Jukebox && typeof window.Jukebox.getSongSortLockTooltip === 'function')
              ? window.Jukebox.getSongSortLockTooltip()
              : labelText;
          // 锁 / 开锁：和首页内嵌同一套登记表图标（core.js 的 setButtonIcon 原地换）
          if (window.Jukebox && typeof window.Jukebox.setButtonIcon === 'function') {
              window.Jukebox.setButtonIcon(btn, unlocked ? 'unlock' : 'lock', 'nk-icon--xs');
          }
          btn.setAttribute('aria-label', labelText);
          btn.removeAttribute('title');
          btn.dataset.tooltip = tooltipText;
          if (window.Jukebox && typeof window.Jukebox.refreshTooltip === 'function') {
              window.Jukebox.refreshTooltip(btn);
          }
      }

      // Add a compact Now Playing strip inside the bottom dock matching in-page music_ui DNA.
      var controlsRow = container.querySelector('.jukebox-controls-row');
      var nowTitleEl = null;
      var nowArtistEl = null;
      if (controlsRow && !controlsRow.querySelector('.jukebox-now-strip')) {
          var strip = document.createElement('div');
          strip.className = 'jukebox-now-strip';
          strip.innerHTML =
              '<div class="jukebox-now-cover" aria-hidden="true">' + RECORD_HTML + '<span class="jukebox-sleeve"></span>' +
                  '<span class="jukebox-now-eq">' +
                      '<span class="jukebox-now-eq-bar"></span>' +
                      '<span class="jukebox-now-eq-bar"></span>' +
                      '<span class="jukebox-now-eq-bar"></span>' +
                  '</span>' +
              '</div>' +
              '<div class="jukebox-now-copy">' +
                  '<div class="jukebox-now-title" id="jukebox-now-title"></div>' +
                  '<div class="jukebox-now-artist" id="jukebox-now-artist"></div>' +
              '</div>';
          controlsRow.insertBefore(strip, controlsRow.firstChild);
          nowTitleEl = strip.querySelector('#jukebox-now-title');
          nowArtistEl = strip.querySelector('#jukebox-now-artist');
      }

      var sleeveEl = container.querySelector('.jukebox-sleeve');
      function syncCover(song) {
          var id = coverFor(song);
          // 贴纸脚本没到时先留一张空封套，到了再补（见文件末尾）
          if (!sleeveEl || sleeveEl.dataset.cover === id || !window.NekoStickers) return;
          sleeveEl.dataset.cover = id;
          sleeveEl.replaceChildren(window.NekoStickers.create(id, { className: 'nk-sticker--stage' }));
      }

      function syncSleeveRoom() {
          // 点歌台关掉时这块面板会从页面上摘走，尺寸变成 0 也会走到这里：不再看着它，好让它被回收
          if (room && !container.isConnected) { room.disconnect(); room = null; return; }
          syncHeaderRoom();
          if (!controlsRow) return;
          var calibration = container.querySelector('.jukebox-calibration-panel');
          var minHeight = calibration && calibration.offsetHeight ? SLEEVE_MIN_HEIGHT_CALIBRATING : SLEEVE_MIN_HEIGHT;
          controlsRow.classList.toggle('has-sleeve', controlsRow.offsetWidth >= SLEEVE_MIN_WIDTH && container.clientHeight >= minHeight);
      }
      var room = null;
      // 挪到下一帧再量：在观察回调里直接改标题栏的宽度，浏览器会报 ResizeObserver loop
      var roomFrame = 0;
      function queueSleeveRoom() {
          if (roomFrame) return;
          roomFrame = requestAnimationFrame(function() {
              roomFrame = 0;
              syncSleeveRoom();
          });
      }
      if (typeof ResizeObserver === 'function') {
          room = new ResizeObserver(queueSleeveRoom);
          room.observe(container);
          var calibrationSection = container.querySelector('.jukebox-calibration-section');
          if (calibrationSection) room.observe(calibrationSection);
          // 置顶钮是后来才露出来的，标题栏右边会变宽
          if (headerButtons) room.observe(headerButtons);
      }

      function syncProgressFill() {
          var slider = document.getElementById('jukebox-progress-slider');
          if (!slider) return;
          var max = parseFloat(slider.max) || 100;
          var val = parseFloat(slider.value) || 0;
          var pct = max > 0 ? Math.max(0, Math.min(100, (val / max) * 100)) : 0;
          slider.style.setProperty('--jb-progress', pct.toFixed(2) + '%');
      }

      function syncVolumeFill() {
          var slider = document.getElementById('jukebox-volume-slider');
          var track = container.querySelector('.jukebox-volume-track');
          if (!slider || !track) return;
          var val = parseFloat(slider.value);
          var pct = Number.isFinite(val) ? Math.max(0, Math.min(100, val * 100)) : 100;
          track.style.setProperty('--jb-volume', pct.toFixed(1) + '%');
      }

      function syncNowPlaying() {
          var state = window.Jukebox && window.Jukebox.State;
          var song = state && state.currentSong;
          var playing = Boolean(state && state.isPlaying && !state.isPaused);
          if (controlsRow) {
              controlsRow.classList.toggle('is-playing', playing);
          }
          syncCover(song);
          if (nowTitleEl) {
              nowTitleEl.textContent = song && song.name
                  ? song.name
                  : (typeof window.t === 'function' ? window.t('Jukebox.ready', '准备就绪') : '准备就绪');
          }
          if (nowArtistEl) {
              var count = state && Array.isArray(state.songs) ? state.songs.length : 0;
              var countUnit = count === 1
                  ? (typeof window.t === 'function' ? window.t('Jukebox.song', '歌曲') : '歌曲')
                  : (typeof window.t === 'function' ? window.t('Jukebox.songs', '歌曲') : '歌曲');
              nowArtistEl.textContent = song
                  ? (song.artist || (typeof window.t === 'function' ? window.t('Jukebox.unknown', '未知') : '未知'))
                  : (count > 0 ? count + ' ' + countUnit : '');
          }
          if (listCountEl) {
              var listCount = state && Array.isArray(state.songs) ? state.songs.length : 0;
              listCountEl.textContent = String(listCount);
          }
          var toolbarLabelEl = container.querySelector('.jukebox-list-toolbar-label');
          if (toolbarLabelEl && typeof window.t === 'function') {
              toolbarLabelEl.textContent = window.t('Jukebox.songs', '歌曲');
          }
          syncNoticePreview();
          syncProgressFill();
          syncVolumeFill();
          syncSortLockButton();
      }

      function clearStatusError() {
          var statusEl = document.getElementById('jukebox-status-text');
          if (statusEl) {
              statusEl.classList.remove('is-error');
              statusEl.style.color = '';
          }
          syncStatusTip();
      }

      var progressSlider = document.getElementById('jukebox-progress-slider');
      if (progressSlider) {
          progressSlider.addEventListener('input', syncProgressFill);
          progressSlider.addEventListener('change', syncProgressFill);
      }
      var volumeSlider = document.getElementById('jukebox-volume-slider');
      if (volumeSlider) {
          volumeSlider.addEventListener('input', syncVolumeFill);
          volumeSlider.addEventListener('change', syncVolumeFill);
      }

      // 点歌台关掉再开会重建一块新面板：钩子只挂一次，永远作用在眼前这一块上
      view = {
          nowPlaying: syncNowPlaying,
          progress: syncProgressFill,
          volume: syncVolumeFill,
          notice: syncNoticePreview,
          header: syncHeaderRoom,
          statusTip: syncStatusTip,
          clearError: clearStatusError
      };
      hookJukebox(window.Jukebox);
      syncNowPlaying();
      syncHeaderRoom();
  }

  // 管理面板（manager.js 的 create 建出来的那一块）：页签、关闭钮、导出和删除按钮、上传条
  function applyManager(panel) {
      if (!panel || panel.dataset.stellarEnhanced === 'true') return;
      panel.dataset.stellarEnhanced = 'true';

      var header = panel.querySelector('.sam-header');
      if (header) header.classList.add('nk-page-header');

      var title = panel.querySelector('.sam-title');
      if (title) title.classList.add('nk-page-header__title');

      var tabs = panel.querySelector('.sam-tabs');
      if (tabs) {
          tabs.classList.add('nk-seg');
          tabs.setAttribute('role', 'tablist');
          tabs.querySelectorAll('.sam-tab').forEach(function(tab) {
              var active = tab.classList.contains('active');
              tab.setAttribute('role', 'tab');
              tab.setAttribute('aria-selected', active ? 'true' : 'false');
              tab.setAttribute('tabindex', active ? '0' : '-1');
          });
      }

      var closeBtn = panel.querySelector('.sam-close-btn');
      if (closeBtn && window.NekoIcons) {
          // 和别的窗口关闭钮一样：登记表 x，16px。登记表没加载到就留着原来的叉
          closeBtn.replaceChildren(window.NekoIcons.create('x', { className: 'nk-icon--sm' }));
      }

      panel.querySelectorAll('.sam-btn-export-all, .sam-btn-export-selected').forEach(function(btn) {
          btn.classList.add('nk-btn', 'nk-btn--secondary', 'nk-btn--sm');
      });

      var dangerBtn = panel.querySelector('.sam-btn-song-danger');
      if (dangerBtn) {
          dangerBtn.classList.add('nk-btn', 'nk-btn--danger', 'nk-btn--sm');
      }

      // Reorder DOM so upload strip precedes action buttons (visual order == Tab focus order).
      var footer = panel.querySelector('.sam-footer');
      var unifiedHint = footer && footer.querySelector('.sam-unified-hint');
      var footerButtons = footer && footer.querySelector('.sam-footer-buttons');
      if (footer && unifiedHint && footerButtons && unifiedHint.compareDocumentPosition(footerButtons) & Node.DOCUMENT_POSITION_PRECEDING) {
          footer.insertBefore(unifiedHint, footerButtons);
      }

      var hintNormal = panel.querySelector('.sam-hint-normal');
      var clickAdd = panel.querySelector('.sam-click-add');
      if (clickAdd) {
          clickAdd.classList.add('nk-btn', 'nk-btn--primary', 'nk-btn--sm');
          clickAdd.setAttribute('role', 'button');
          clickAdd.setAttribute('tabindex', '0');
          clickAdd.addEventListener('keydown', function(ev) {
              if (ev.key === 'Enter' || ev.key === ' ') {
                  ev.preventDefault();
                  clickAdd.click();
              }
          });
      }
      if (hintNormal && clickAdd) {
          var leadTexts = [];
          var toRemove = [];
          Array.prototype.forEach.call(hintNormal.childNodes, function(node) {
              if (node === clickAdd) return;
              if (node.nodeType === 3) {
                  var cleaned = String(node.textContent || '').replace(/\s*[·•]\s*$/, '').trim();
                  if (cleaned) leadTexts.push(cleaned);
                  toRemove.push(node);
              }
          });
          toRemove.forEach(function(node) {
              if (node.parentNode) node.parentNode.removeChild(node);
          });
          if (leadTexts.length && !hintNormal.querySelector('.sam-hint-copy')) {
              var copyEl = document.createElement('span');
              copyEl.className = 'sam-hint-copy';
              copyEl.textContent = leadTexts.join(' ');
              hintNormal.insertBefore(copyEl, clickAdd);
          }
      }
  }

  function sync() {
    if (view) view.nowPlaying();
  }

  window.NekoJukeboxDress = { apply: apply, applyManager: applyManager, sync: sync };

  if (window.i18n && typeof window.i18n.on === 'function') window.i18n.on('languageChanged', sync);
  window.addEventListener('localechange', sync);

  // 贴纸脚本不和播放脚本排队，可能比这里晚到
  var stickersScript = document.getElementById('neko-stickers-script');
  if (stickersScript && !window.NekoStickers) stickersScript.addEventListener('load', sync, { once: true });
})();
