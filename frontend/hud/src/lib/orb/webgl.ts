import { PHASE_WRAP, WAVE_POINTS, type OrbFrame } from './animator';

/**
 * How much fine texture (uneven rim, dust, woven core) a canvas this many pixels wide can show. None on the small
 * mark beside the conversation, where it would only be noise.
 */
export function orbDetail(px: number): number {
  return Math.min(1, Math.max(0, (px - 120) / 120));
}

const VERT = `#version 300 es
in vec2 aPos;
void main() { gl_Position = vec4(aPos, 0.0, 1.0); }
`;

/**
 * One full-screen quad, everything drawn analytically in the fragment shader (PLAN.md §2.14).
 * Polar coordinates: rings, tick marks, arcs, wake segments, a radial waveform and a few particles. On a large canvas
 * also a textured layer (uDetail): an uneven, worn rim shedding dust, a soft radar wedge and a woven core.
 */
const FRAG = `#version 300 es
precision highp float;
#define TAU 6.2831853
#define WRAP ${PHASE_WRAP}.0
#define WAVE ${WAVE_POINTS}
uniform vec2 uRes;
uniform float uTime;
uniform vec3 uColor;
uniform float uCore;
uniform float uRadius;
uniform float uAlpha;
uniform float uArc;
uniform float uCounterAngle;
uniform float uSweepAngle;
uniform float uSegments;
uniform float uSegActive;
uniform float uSegPulse;
uniform float uBroken;
uniform float uFlash;
uniform float uLevel;
uniform float uParticles;
uniform float uCounter;
uniform float uSweep;
uniform float uSpeaking;
uniform float uFx;
uniform float uDetail;
uniform float uPhase;
uniform float uRadar;
uniform float uOpen;
uniform float uWave[WAVE];
out vec4 outColor;

float band(float d, float r, float w) { return 1.0 - smoothstep(0.0, w, abs(d - r)); }
// 1 inside an arc starting at 'start' of angular length 'len', soft edges.
float arc(float a, float start, float len) {
  float x = mod(a - start, TAU);
  float e = 0.05;
  return smoothstep(0.0, e, x) * (1.0 - smoothstep(len - e, len, x));
}

float hash(vec2 c) {
  vec3 q = fract(vec3(c.xyx) * 0.1031);
  q += dot(q, q.yzx + 33.33);
  return fract((q.x + q.y) * q.z);
}
// Smooth noise around the circle, -1..1. 'n' cells per turn, so there is no seam; 'speed' must be a whole number so
// that it repeats when uPhase wraps.
float rim(float turn, float n, float speed) {
  vec2 q = vec2(turn * n, uPhase * speed);
  vec2 i = floor(q);
  vec2 f = fract(q);
  f = f * f * (3.0 - 2.0 * f);
  float x1 = mod(i.x + 1.0, n);
  float y0 = mod(i.y, WRAP);
  float y1 = mod(i.y + 1.0, WRAP);
  return 2.0 * mix(mix(hash(vec2(i.x, y0)), hash(vec2(x1, y0)), f.x), mix(hash(vec2(i.x, y1)), hash(vec2(x1, y1)), f.x), f.y) - 1.0;
}
// One layer of dust: at most one grain per polar cell, thinning out with distance 'h' beyond the rim.
float dust(float turn, float h, float n, float size, float dir) {
  vec2 q = vec2(fract(turn + dir * uPhase / WRAP) * n, h / size);
  vec2 c = floor(q);
  float r1 = hash(c + n);
  float r2 = hash(c + n + 57.0);
  vec2 at = vec2(0.25 + 0.5 * r1, 0.25 + 0.5 * r2);
  float grain = 1.0 - smoothstep(0.05, 0.3, length(fract(q) - at));
  float keep = step(r2, 0.75 * exp(-abs(h) * 16.0));
  return grain * keep * (0.45 + 0.55 * sin(uPhase / WRAP * TAU * floor(6.0 + 20.0 * r1) + r2 * TAU));
}

void main() {
  vec2 p = (gl_FragCoord.xy - 0.5 * uRes) / (0.5 * min(uRes.x, uRes.y));
  float d = length(p);
  float a = atan(p.y, p.x) + 3.14159265;
  float R = uRadius;

  // Radial waveform displacement (speaking). Mirror around the circle so it is seamless.
  float u = (a / TAU) * 2.0;
  u = u > 1.0 ? 2.0 - u : u;
  float fi = u * float(WAVE - 1);
  int i0 = int(floor(fi));
  int i1 = min(i0 + 1, WAVE - 1);
  float w = mix(uWave[i0], uWave[i1], fract(fi));
  float rr = R + uSpeaking * w * 0.2;

  // The rim wanders and wears thin in places. Only worth computing near the ring.
  float turn = a / TAU;
  float worn = 1.0;
  float whole = 1.0 - uBroken;
  // While waking, the rim steps back so the four progress segments stay readable.
  float back = 1.0 - 0.65 * uDetail * step(0.5, uSegments);
  bool nearRim = uDetail > 0.0 && abs(d - rr) < 0.3;
  if (nearRim) {
    rr += uDetail * (0.016 * rim(turn, 5.0, 1.0) + 0.008 * rim(turn, 14.0, 2.0) + 0.004 * rim(turn, 40.0, 3.0));
    worn = mix(1.0, 0.72 + 0.5 * rim(turn, 9.0, 1.0), uDetail);
  }

  float v = 0.0;
  float hot = 0.0; // light that runs toward white

  // Main ring: segmented dashes drifting with arc angle; solid while speaking.
  float dash = mix(smoothstep(-0.3, 0.1, sin((a - uArc) * 24.0)), 1.0, uSpeaking);
  float gapMask = 1.0 - uBroken * arc(a, 0.9, 0.7);
  float ring = band(d, rr, 0.012) * mix(1.0, dash, 0.55) * gapMask;
  v += ring * 0.95 * worn * back;
  v += band(d, rr, 0.05) * 0.18 * gapMask;

  if (nearRim) {
    float h = d - rr;
    float calm = gapMask * (1.0 - 0.6 * uBroken) * back;
    // A wider glow with an inner wall, so the ring reads as a tube and not as a drawn line.
    v += uDetail * (exp(-h * h * 900.0) * 0.3 * worn + band(h, -0.045, 0.02) * 0.22) * calm;
    float grains = (dust(turn, h, 170.0, 0.024, 1.0) + dust(turn, h, 110.0, 0.036, -1.0)) * uDetail * calm * (0.75 + uLevel);
    // Radar wedge: bright at its head, fading behind it, and it lights the dust it passes.
    float lag = mod(uRadar - a, TAU);
    float wedge = exp(-lag * 1.5) * smoothstep(0.0, 0.05, lag) * uDetail * whole * (1.0 - step(0.5, uSegments));
    v += wedge * band(d, rr - 0.02, 0.1) * 0.5;
    v += grains * (1.0 + wedge * 1.5);
    hot += grains * 0.5 + wedge * ring * 0.9;
  }

  // Inside: fine lines and a woven disc that turns both ways at once.
  if (uDetail > 0.0 && d < R) {
    v += uDetail * (band(d, R * 0.76, 0.005) * 0.3 + band(d, R * 0.68, 0.004) * 0.18) * (1.0 - 0.6 * uBroken);
    float disc = 1.0 - smoothstep(R * 0.5, R * 0.53, d);
    float spin = uPhase / WRAP * TAU;
    float weave = (0.5 + 0.5 * sin(a * 48.0 + spin * 24.0)) * (0.5 + 0.5 * sin(d * 150.0))
                + (0.5 + 0.5 * sin(a * 36.0 - spin * 18.0)) * (0.5 + 0.5 * sin(d * 105.0 - spin * 12.0));
    weave *= smoothstep(0.03, 0.16, d); // the spokes would run together at the centre
    v += uDetail * disc * weave * (0.06 + 0.22 * uCore) * (0.7 + 0.8 * uLevel) * (1.0 - 0.7 * uBroken);
    v += uDetail * band(d, R * 0.52, 0.01) * (0.28 + 0.4 * uLevel) * (1.0 - 0.6 * uBroken);
  }

  // Tick marks outside the ring.
  float ticks = step(fract(a / TAU * 72.0), 0.12) * band(d, R * 1.13, 0.01);
  v += ticks * 0.35 * gapMask;

  // Slowly rotating accent arc (idle/listening drift).
  v += band(d, R * 1.05, 0.007) * arc(a, uArc, 1.1) * 0.55;

  // Thinking: counter-rotating arcs.
  v += uCounter * band(d, R * 0.84, 0.014) * arc(a, uCounterAngle, 1.9) * 0.9;
  v += uCounter * band(d, R * 1.08, 0.012) * arc(a, -uCounterAngle * 0.8 + 3.2, 1.5) * 0.8;

  // Wake segments: four 78 degree segments. Done ones solid, active one pulsing, rest dim outline.
  if (uSegments > 0.5) {
    float seg = floor(a / (TAU / 4.0));
    float local = mod(a, TAU / 4.0);
    float inSeg = smoothstep(0.0, 0.04, local) * (1.0 - smoothstep(TAU / 4.0 - 0.3, TAU / 4.0 - 0.26, local));
    float done = step(seg + 0.5, uSegActive);
    float act = 1.0 - step(0.5, abs(seg - uSegActive));
    float lvl = done * 0.95 + act * (0.45 + 0.5 * uSegPulse) + (1.0 - done) * (1.0 - act) * 0.16;
    v += band(d, R * 0.9, 0.022) * inSeg * lvl;
    v += uSweep * band(d, R * 1.1, 0.01) * arc(a, uSweepAngle, 1.2) * 0.85;
  }

  // Orbiting particles (thinking).
  if (uParticles > 0.5) {
    for (int k = 0; k < 10; k++) {
      float fk = float(k);
      float ang = uTime * (0.5 + 0.17 * fk) * (mod(fk, 2.0) < 1.0 ? 1.0 : -1.0) + fk * 0.628;
      float pr = R * (0.7 + 0.05 * fk);
      vec2 pp = vec2(cos(ang), sin(ang)) * pr;
      v += (1.0 - smoothstep(0.0, 0.022, length(p - pp))) * 0.9;
    }
  }

  // Core glow; it also swells with the audio level.
  float core = exp(-d * d * 9.0) * uCore + exp(-d * d * 60.0) * uCore * 0.6;
  v += core;

  // Power-up: everything appears from the centre outwards. At uOpen = 1 this is exactly 1.
  float shown = smoothstep(0.0, 0.3, uOpen * 1.3 - d);
  v *= shown;
  vec3 col = mix(uColor, vec3(1.0), clamp(hot, 0.0, 1.0) * 0.6) * v;
  // Error flash: red wash from the centre.
  col += vec3(1.0, 0.3, 0.36) * uFlash * exp(-d * d * 2.5) * 0.8;
  // Soft vignette so the quad never shows a hard edge.
  float fade = 1.0 - smoothstep(0.92, 1.0, d);
  // Scanlines (full tier only).
  float scan = 1.0 - uFx * 0.06 * (0.5 + 0.5 * sin(gl_FragCoord.y * 3.14159));
  float alpha = clamp(max(max(col.r, col.g), col.b), 0.0, 1.0) * uAlpha * fade;
  outColor = vec4(col * scan * uAlpha * fade, alpha);
}
`;

type Uniforms = Record<string, WebGLUniformLocation | null>;

export class WebglOrb {
  private gl: WebGL2RenderingContext;
  private program: WebGLProgram;
  private u: Uniforms = {};
  private lost = false;
  private waveBuf = new Float32Array(WAVE_POINTS);
  onLost: (() => void) | null = null;

  private constructor(
    private canvas: HTMLCanvasElement,
    gl: WebGL2RenderingContext,
    program: WebGLProgram
  ) {
    this.gl = gl;
    this.program = program;
    for (const name of [
      'uRes', 'uTime', 'uColor', 'uCore', 'uRadius', 'uAlpha', 'uArc', 'uCounterAngle', 'uSweepAngle', 'uSegments',
      'uSegActive', 'uSegPulse', 'uBroken', 'uFlash', 'uLevel', 'uParticles', 'uCounter', 'uSweep', 'uSpeaking', 'uFx',
      'uDetail', 'uPhase', 'uRadar', 'uOpen', 'uWave'
    ]) {
      this.u[name] = gl.getUniformLocation(program, name);
    }
    canvas.addEventListener('webglcontextlost', (e) => {
      e.preventDefault();
      this.lost = true;
      this.onLost?.();
    });
  }

  /** Returns null when WebGL2 or the shader is unavailable; the caller falls back to the lite renderer. */
  static create(canvas: HTMLCanvasElement): WebglOrb | null {
    let gl: WebGL2RenderingContext | null = null;
    try {
      gl = canvas.getContext('webgl2', { alpha: true, antialias: false, depth: false, stencil: false, powerPreference: 'low-power' });
    } catch {
      return null;
    }
    if (!gl) return null;
    const compile = (type: number, src: string): WebGLShader | null => {
      const sh = gl.createShader(type);
      if (!sh) return null;
      gl.shaderSource(sh, src);
      gl.compileShader(sh);
      if (!gl.getShaderParameter(sh, gl.COMPILE_STATUS)) {
        console.warn('orb shader failed to compile', gl.getShaderInfoLog(sh));
        return null;
      }
      return sh;
    };
    const vs = compile(gl.VERTEX_SHADER, VERT);
    const fs = compile(gl.FRAGMENT_SHADER, FRAG);
    if (!vs || !fs) return null;
    const program = gl.createProgram();
    if (!program) return null;
    gl.attachShader(program, vs);
    gl.attachShader(program, fs);
    gl.linkProgram(program);
    if (!gl.getProgramParameter(program, gl.LINK_STATUS)) {
      console.warn('orb program failed to link', gl.getProgramInfoLog(program));
      return null;
    }
    const buf = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, buf);
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]), gl.STATIC_DRAW);
    const loc = gl.getAttribLocation(program, 'aPos');
    gl.enableVertexAttribArray(loc);
    gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0);
    gl.useProgram(program);
    gl.disable(gl.DEPTH_TEST);
    gl.enable(gl.BLEND);
    gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
    return new WebglOrb(canvas, gl, program);
  }

  resize(width: number, height: number): void {
    if (this.canvas.width !== width || this.canvas.height !== height) {
      this.canvas.width = width;
      this.canvas.height = height;
    }
    this.gl.viewport(0, 0, width, height);
  }

  draw(f: OrbFrame): void {
    if (this.lost) return;
    const { gl, u } = this;
    gl.clearColor(0, 0, 0, 0);
    gl.clear(gl.COLOR_BUFFER_BIT);
    gl.uniform2f(u.uRes ?? null, this.canvas.width, this.canvas.height);
    gl.uniform1f(u.uTime ?? null, f.time);
    gl.uniform3f(u.uColor ?? null, f.color[0], f.color[1], f.color[2]);
    gl.uniform1f(u.uCore ?? null, f.core);
    gl.uniform1f(u.uRadius ?? null, f.radius);
    gl.uniform1f(u.uAlpha ?? null, f.alpha);
    gl.uniform1f(u.uArc ?? null, f.arcAngle);
    gl.uniform1f(u.uCounterAngle ?? null, f.counterAngle);
    gl.uniform1f(u.uSweepAngle ?? null, f.sweepAngle);
    gl.uniform1f(u.uSegments ?? null, f.segments);
    gl.uniform1f(u.uSegActive ?? null, f.segActive);
    gl.uniform1f(u.uSegPulse ?? null, f.segPulse);
    gl.uniform1f(u.uBroken ?? null, f.broken);
    gl.uniform1f(u.uFlash ?? null, f.flash);
    gl.uniform1f(u.uLevel ?? null, f.level);
    gl.uniform1f(u.uParticles ?? null, f.particles);
    gl.uniform1f(u.uCounter ?? null, f.counter);
    gl.uniform1f(u.uSweep ?? null, f.sweep);
    gl.uniform1f(u.uSpeaking ?? null, f.speaking);
    gl.uniform1f(u.uFx ?? null, f.fx);
    gl.uniform1f(u.uDetail ?? null, orbDetail(Math.min(this.canvas.width, this.canvas.height)) * f.fx);
    gl.uniform1f(u.uPhase ?? null, f.phase);
    gl.uniform1f(u.uRadar ?? null, f.radarAngle);
    gl.uniform1f(u.uOpen ?? null, f.open);
    for (let i = 0; i < WAVE_POINTS; i++) this.waveBuf[i] = f.wave[i] ?? 0;
    gl.uniform1fv(u.uWave ?? null, this.waveBuf);
    gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
  }

  dispose(): void {
    // Keep the context alive: the effect may re-create a renderer on the same canvas, and a lost
    // context can't be revived. Discarding the <canvas> element (keyed by tier) releases it.
    if (!this.lost) this.gl.deleteProgram(this.program);
  }
}
