/**
 * 点歌台外壳的整理：提示收成一条能展开的、歌单上面带数目和排序锁、底部多一块「正在播放」。
 * 桌面端的独立窗口（templates/jukebox.html）和首页里直接打开的点歌台（shell.js 的 buildUI）共用，
 * 样子在 static/css/jukebox_window.css。只动外壳的 DOM，不碰播放逻辑。
 */
(function() {
  'use strict';

  var view = null;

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
      after(['refreshLocale'], function(v) { v.notice(); v.nowPlaying(); });
      after(['showError'], function() {
          var status = document.getElementById('jukebox-status-text');
          if (!status) return;
          status.style.color = '';
          status.classList.add('is-error');
      });
  }

  function apply(container) {
      if (!container || container.dataset.stellarEnhanced === 'true') return;
      container.dataset.stellarEnhanced = 'true';

      var header = container.querySelector('.jukebox-header');
      if (header) {
          header.classList.add('nk-titlebar');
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
              '<div class="jukebox-now-cover" aria-hidden="true">' +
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
          clearError: clearStatusError
      };
      hookJukebox(window.Jukebox);
      syncNowPlaying();
  }

  function sync() {
    if (view) view.nowPlaying();
  }

  window.NekoJukeboxDress = { apply: apply, sync: sync };

  if (window.i18n && typeof window.i18n.on === 'function') window.i18n.on('languageChanged', sync);
  window.addEventListener('localechange', sync);
})();
