// Executed inside Chromium by test_liquid_glass_webgl.py. Deliberately uses
// only WebGL2: a null context, compile failure, link failure, GL error, or an
// empty readPixels result must reject instead of silently passing.
input => {
  const shaders = input.sources;
  const renderers = [];
  const programs = [];
  const pixels = {};
  const values = {
    uResolution: [8, 8], uQuad: [0, 0, 8, 8], uBox: [0, 0, 8, 8],
    uLocalSize: [8, 8], uInverse: [1, 0, 0, 1], uBend: [0.1, 0.1],
    uPointer: [4, 4], uAccent: [0.3, 0.7, 1, 1],
    uTime: 1, uAnimate: 0, uBrightness: 1, uGrid: 1, uOpacity: 1,
    uPressure: 0.2, uEnergy: 0.5, uRadius: 2, uScale: 1,
    uRefraction: 0.9, uBlur: 0.24, uDispersion: 0.65, uTint: 0.5,
    uDark: 0, uCompare: 0, uHover: 1, uOpticKind: 1,
  };
  for (const name of [input.program]) {
    // A fresh context per program also avoids SwiftShader state/cache surprises
    // when several shaders share one context in a single synchronous task.
    const canvas = document.createElement('canvas');
    canvas.width = 8;
    canvas.height = 8;
    const gl = canvas.getContext('webgl2', {
      alpha: true, antialias: false, preserveDrawingBuffer: true,
    });
    if (!gl) throw new Error(`${name}: WebGL2 unavailable: refusing to skip the shader gate`);
    const debug = gl.getExtension('WEBGL_debug_renderer_info');
    renderers.push(debug
      ? gl.getParameter(debug.UNMASKED_RENDERER_WEBGL)
      : gl.getParameter(gl.RENDERER));
    const compile = (type, source) => {
      const shader = gl.createShader(type);
      gl.shaderSource(shader, source);
      gl.compileShader(shader);
      if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) {
        throw new Error(`GLSL compile failed (${type === gl.VERTEX_SHADER ? 'vertex' : 'fragment'}): ${gl.getShaderInfoLog(shader)}\n${source}`);
      }
      return shader;
    };

    const vertex = compile(gl.VERTEX_SHADER, shaders.VERTEX);
    const fragment = compile(gl.FRAGMENT_SHADER, shaders[name]);
    const program = gl.createProgram();
    gl.attachShader(program, vertex);
    gl.attachShader(program, fragment);
    gl.bindAttribLocation(program, 0, 'aPosition');
    gl.linkProgram(program);
    gl.deleteShader(vertex);
    gl.deleteShader(fragment);
    if (!gl.getProgramParameter(program, gl.LINK_STATUS)) {
      throw new Error(`${name} link failed: ${gl.getProgramInfoLog(program)}`);
    }
    programs.push(name);

    const vao = gl.createVertexArray();
    gl.bindVertexArray(vao);
    const buffer = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, -1, 1, 1, -1, 1, 1]), gl.STATIC_DRAW);
    gl.enableVertexAttribArray(0);
    gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);
    const texture = gl.createTexture();
    gl.bindTexture(gl.TEXTURE_2D, texture);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, 1, 1, 0, gl.RGBA, gl.UNSIGNED_BYTE,
      new Uint8Array([220, 235, 255, 255]));

    // Read from an explicit framebuffer rather than the canvas default buffer.
    // Headless SwiftShader may discard a detached canvas after present, which
    // makes even a clear/readPixels sentinel intermittently read as zero.
    const renderTexture = gl.createTexture();
    gl.bindTexture(gl.TEXTURE_2D, renderTexture);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA8, 8, 8, 0, gl.RGBA, gl.UNSIGNED_BYTE, null);
    const framebuffer = gl.createFramebuffer();
    gl.bindFramebuffer(gl.FRAMEBUFFER, framebuffer);
    gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, renderTexture, 0);
    if (gl.checkFramebufferStatus(gl.FRAMEBUFFER) !== gl.FRAMEBUFFER_COMPLETE) {
      throw new Error(`${name}: test framebuffer is incomplete`);
    }
    gl.bindTexture(gl.TEXTURE_2D, texture);

    gl.useProgram(program);
    const count = gl.getProgramParameter(program, gl.ACTIVE_UNIFORMS);
    for (let i = 0; i < count; i++) {
      const uniform = gl.getActiveUniform(program, i);
      const location = gl.getUniformLocation(program, uniform.name);
      if (uniform.type === gl.SAMPLER_2D) gl.uniform1i(location, 0);
      else if (uniform.name in values) {
        const value = values[uniform.name];
        if (uniform.type === gl.FLOAT) gl.uniform1f(location, value);
        else if (uniform.type === gl.FLOAT_VEC2) gl.uniform2fv(location, value);
        else if (uniform.type === gl.FLOAT_VEC4) gl.uniform4fv(location, value);
        else if (uniform.type === gl.FLOAT_MAT2) gl.uniformMatrix2fv(location, false, value);
        else throw new Error(`Unhandled ${name} uniform ${uniform.name}: ${uniform.type}`);
      }
    }
    gl.viewport(0, 0, 8, 8);
    const rgba = new Uint8Array(4);
    // A non-zero clear sentinel proves readPixels sees a live framebuffer even
    // on headless software drivers whose compositor never presents the canvas.
    // The production fullscreen quad must alter the center pixel; shader-specific
    // values vary with lens/material branches.
    gl.clearColor(0.05, 0.1, 0.15, 1);
    gl.clear(gl.COLOR_BUFFER_BIT);
    gl.finish();
    gl.readPixels(4, 4, 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, rgba);
    if (rgba[3] !== 255 || rgba[0] + rgba[1] + rgba[2] === 0) {
      throw new Error(`${name}: framebuffer readback is empty before the shader draw`);
    }
    const clearRgba = [...rgba];
    gl.drawArrays(gl.TRIANGLES, 0, 6);
    gl.finish();
    gl.readPixels(4, 4, 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, rgba);
    if (rgba.every((value, index) => value === clearRgba[index])) {
      throw new Error(`${name}: shader draw left the center pixel unchanged from clear color ${clearRgba}`);
    }
    pixels[name] = { rgba: [...rgba], alpha: rgba[3], sum: rgba[0] + rgba[1] + rgba[2] };
    const error = gl.getError();
    if (error !== gl.NO_ERROR) throw new Error(`${name} GL error after draw/readPixels: ${error}`);
    canvas.remove();
  }
  return { renderer: renderers[0], programs, pixels };
}
