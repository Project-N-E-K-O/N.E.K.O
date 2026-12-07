/* Native ambient-effect preview. No network, host API, or theme installation. */
(function () {
  'use strict';

  var VERTEX_SHADER = [
    'attribute vec2 a_position;',
    'void main() { gl_Position = vec4(a_position, 0.0, 1.0); }'
  ].join('\n');

  var FRAGMENT_SHADER = [
    'precision mediump float;',
    'uniform vec2 u_resolution;',
    'uniform float u_time;',
    'uniform vec3 u_color;',
    'uniform float u_strength;',
    'uniform float u_noise;',
    'float hash(vec2 p) {',
    '  p = fract(p * vec2(123.34, 456.21));',
    '  p += dot(p, p + 45.32);',
    '  return fract(p.x * p.y);',
    '}',
    'void main() {',
    '  vec2 p = (gl_FragCoord.xy - 0.5 * u_resolution.xy) / u_resolution.y;',
    '  float t = u_time * 0.16;',
    '  float a = exp(-5.5 * length(p - vec2(sin(t) * 0.30, cos(t * 0.8) * 0.20)));',
    '  float b = exp(-7.0 * length(p - vec2(cos(t * 0.7 + 2.0) * -0.34, sin(t * 0.6 + 1.0) * 0.24)));',
    '  float field = (a + b) * u_strength;',
    '  float grain = (hash(gl_FragCoord.xy + floor(u_time * 8.0)) - 0.5) * u_noise * 0.10;',
    '  vec3 color = u_color * max(field + grain, 0.0);',
    '  gl_FragColor = vec4(color, clamp(field * 0.62 + abs(grain), 0.0, 0.72));',
    '}'
  ].join('\n');

  var canvas = null;
  var gl = null;
  var program = null;
  var buffer = null;
  var uniforms = {};
  var frame = 0;
  var startedAt = 0;
  var active = false;
  var strength = 0;
  var noise = 0;
  var color = [0.45, 0.72, 1.0];
  var reducedMotion = false;
  var resizeObserver = null;

  function compile(type, source) {
    var shader = gl.createShader(type);
    gl.shaderSource(shader, source);
    gl.compileShader(shader);
    if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) {
      var message = gl.getShaderInfoLog(shader);
      gl.deleteShader(shader);
      throw new Error(message || 'WebGL shader compilation failed');
    }
    return shader;
  }

  function initialize() {
    if (gl) return true;
    canvas = document.getElementById('preview-webgl');
    if (!canvas) return false;
    try {
      gl = canvas.getContext('webgl', { alpha: true, antialias: false, premultipliedAlpha: false });
      if (!gl) return false;
      var vertex = compile(gl.VERTEX_SHADER, VERTEX_SHADER);
      var fragment = compile(gl.FRAGMENT_SHADER, FRAGMENT_SHADER);
      program = gl.createProgram();
      gl.attachShader(program, vertex);
      gl.attachShader(program, fragment);
      gl.linkProgram(program);
      gl.deleteShader(vertex);
      gl.deleteShader(fragment);
      if (!gl.getProgramParameter(program, gl.LINK_STATUS)) {
        throw new Error(gl.getProgramInfoLog(program) || 'WebGL program link failed');
      }
      gl.useProgram(program);
      buffer = gl.createBuffer();
      gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
      gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
      var position = gl.getAttribLocation(program, 'a_position');
      gl.enableVertexAttribArray(position);
      gl.vertexAttribPointer(position, 2, gl.FLOAT, false, 0, 0);
      ['u_resolution', 'u_time', 'u_color', 'u_strength', 'u_noise'].forEach(function (name) {
        uniforms[name] = gl.getUniformLocation(program, name);
      });
      gl.enable(gl.BLEND);
      gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA);
      if (typeof ResizeObserver === 'function') {
        resizeObserver = new ResizeObserver(resize);
        resizeObserver.observe(canvas);
      }
      window.addEventListener('resize', resize, { passive: true });
      reducedMotion = !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
      resize();
      return true;
    } catch (error) {
      gl = null;
      canvas.style.display = 'none';
      return false;
    }
  }

  function resize() {
    if (!gl || !canvas) return;
    var rect = canvas.getBoundingClientRect();
    var ratio = Math.min(window.devicePixelRatio || 1, 2);
    var width = Math.max(1, Math.round(rect.width * ratio));
    var height = Math.max(1, Math.round(rect.height * ratio));
    if (canvas.width !== width || canvas.height !== height) {
      canvas.width = width;
      canvas.height = height;
      gl.viewport(0, 0, width, height);
    }
    if (active && reducedMotion) draw(0);
  }

  function numberValue(raw, fallback) {
    if (raw === null || raw === undefined || raw === '') return fallback;
    var text = String(raw).trim();
    var value = parseFloat(text);
    if (!isFinite(value)) return fallback;
    if (text.slice(-1) === '%') value /= 100;
    return value;
  }

  function updateColor(raw) {
    var parsed = typeof window.parseColor === 'function' ? window.parseColor(raw) : null;
    if (parsed) {
      color = [parsed.r / 255, parsed.g / 255, parsed.b / 255];
      return;
    }
    var text = String(raw || '').trim();
    if (/^#[0-9a-f]{6}$/i.test(text)) {
      color = [parseInt(text.slice(1, 3), 16) / 255, parseInt(text.slice(3, 5), 16) / 255, parseInt(text.slice(5, 7), 16) / 255];
    } else if (/^#[0-9a-f]{3}$/i.test(text)) {
      color = [parseInt(text[1] + text[1], 16) / 255, parseInt(text[2] + text[2], 16) / 255, parseInt(text[3] + text[3], 16) / 255];
    }
  }

  function draw(milliseconds) {
    if (!gl || !active) return;
    var time = reducedMotion ? 0 : (milliseconds - startedAt) / 1000;
    gl.useProgram(program);
    gl.uniform2f(uniforms.u_resolution, canvas.width, canvas.height);
    gl.uniform1f(uniforms.u_time, time);
    gl.uniform3f(uniforms.u_color, color[0], color[1], color[2]);
    gl.uniform1f(uniforms.u_strength, strength);
    gl.uniform1f(uniforms.u_noise, noise);
    gl.clearColor(0, 0, 0, 0);
    gl.clear(gl.COLOR_BUFFER_BIT);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
  }

  function tick(milliseconds) {
    if (!active) return;
    draw(milliseconds);
    frame = window.requestAnimationFrame(tick);
  }

  function setActive(next) {
    next = !!next;
    if (active === next) return;
    active = next;
    canvas.style.opacity = active ? '0.62' : '0';
    if (active) {
      startedAt = performance.now();
      if (reducedMotion) draw(startedAt);
      else frame = window.requestAnimationFrame(tick);
    } else if (frame) {
      window.cancelAnimationFrame(frame);
      frame = 0;
      gl.clearColor(0, 0, 0, 0);
      gl.clear(gl.COLOR_BUFFER_BIT);
    }
  }

  function update(preview, read, mode) {
    if (!preview || typeof read !== 'function' || !initialize()) return;
    var glow = numberValue(read('--nts-panel-glow-strength', ''), 0);
    var ambient = numberValue(read('--nts-ambient-glow', ''), 0);
    var caustic = numberValue(read('--nts-glass-caustic', ''), 0);
    strength = Math.max(0, Math.min(1.5, glow + ambient * 0.55 + caustic * 0.25));
    noise = Math.max(0, Math.min(1, numberValue(read('--nts-glass-noise', ''), 0)));
    updateColor(read('--nts-panel-glow-color', mode === 'dark' ? '#78b7ff' : '#9bc9ff'));
    setActive(strength > 0.001 || noise > 0.001);
    if (active) resize();
  }

  window.NekoPreviewGL = { update: update };
}());
