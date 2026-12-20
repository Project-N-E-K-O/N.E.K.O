(() => {
  const assetUrl = '../../assets/tutorial/petals/yui-guide-petal-transition.webp';
  const layer = document.getElementById('petalLayer');
  const replayButton = document.getElementById('replayButton');
  const themeButton = document.getElementById('themeButton');
  const toggleTopButton = document.getElementById('toggleTopButton');
  const durationInput = document.getElementById('durationInput');
  const opacityInput = document.getElementById('opacityInput');
  const durationReadout = document.getElementById('durationReadout');
  const opacityReadout = document.getElementById('opacityReadout');
  const topBand = document.querySelector('.top-band');

  let runId = 0;

  function updateControls() {
    const duration = Number(durationInput.value) || 6200;
    const opacity = (Number(opacityInput.value) || 50) / 100;
    document.documentElement.style.setProperty('--petal-duration', duration + 'ms');
    document.documentElement.style.setProperty('--petal-final-opacity', String(opacity));
    durationReadout.textContent = duration + 'ms';
    opacityReadout.textContent = Math.round(opacity * 100) + '%';
  }

  function replay() {
    updateControls();
    runId += 1;
    layer.textContent = '';
    const img = document.createElement('img');
    img.className = 'petal-sequence';
    img.alt = '';
    img.decoding = 'async';
    img.draggable = false;
    img.src = assetUrl + '?preview=' + runId;
    layer.appendChild(img);
  }

  replayButton.addEventListener('click', replay);
  durationInput.addEventListener('input', replay);
  opacityInput.addEventListener('input', replay);
  themeButton.addEventListener('click', () => {
    document.body.classList.toggle('is-dark');
    themeButton.textContent = document.body.classList.contains('is-dark') ? '浅色' : '深色';
  });
  toggleTopButton.addEventListener('click', () => {
    topBand.hidden = !topBand.hidden;
  });

  replay();
})();
