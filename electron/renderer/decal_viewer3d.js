/**
 * RL Forge — Native Zero-Dependency WebGL 3D Car Decal Viewer
 * Offline-first studio showroom renderer for Rocket League car meshes.
 */
(function (global) {
  "use strict";

  // ── Minimal Column-Major Mat4 Math ─────────────────────────────────────────
  function mat4Perspective(fovyRad, aspect, near, far) {
    const f = 1.0 / Math.tan(fovyRad * 0.5);
    const nf = 1.0 / (near - far);
    const out = new Float32Array(16);
    out[0] = f / Math.max(aspect, 0.001);
    out[5] = f;
    out[10] = (far + near) * nf;
    out[11] = -1.0;
    out[14] = (2.0 * far * near) * nf;
    return out;
  }

  function mat4LookAt(eye, target, up) {
    let zx = eye[0] - target[0];
    let zy = eye[1] - target[1];
    let zz = eye[2] - target[2];
    let len = Math.hypot(zx, zy, zz) || 1.0;
    zx /= len; zy /= len; zz /= len;

    let xx = up[1] * zz - up[2] * zy;
    let xy = up[2] * zx - up[0] * zz;
    let xz = up[0] * zy - up[1] * zx;
    len = Math.hypot(xx, xy, xz);
    if (len < 1e-6) {
      xx = 1; xy = 0; xz = 0;
    } else {
      xx /= len; xy /= len; xz /= len;
    }

    const yx = zy * xz - zz * xy;
    const yy = zz * xx - zx * xz;
    const yz = zx * xy - zy * xx;

    const out = new Float32Array(16);
    out[0] = xx; out[1] = yx; out[2] = zx; out[3] = 0;
    out[4] = xy; out[5] = yy; out[6] = zy; out[7] = 0;
    out[8] = xz; out[9] = yz; out[10] = zz; out[11] = 0;
    out[12] = -(xx * eye[0] + xy * eye[1] + xz * eye[2]);
    out[13] = -(yx * eye[0] + yy * eye[1] + yz * eye[2]);
    out[14] = -(zx * eye[0] + zy * eye[1] + zz * eye[2]);
    out[15] = 1;
    return out;
  }

  function mat4Multiply(a, b) {
    const out = new Float32Array(16);
    for (let col = 0; col < 4; col++) {
      const b0 = b[col * 4];
      const b1 = b[col * 4 + 1];
      const b2 = b[col * 4 + 2];
      const b3 = b[col * 4 + 3];
      out[col * 4]     = a[0] * b0 + a[4] * b1 + a[8]  * b2 + a[12] * b3;
      out[col * 4 + 1] = a[1] * b0 + a[5] * b1 + a[9]  * b2 + a[13] * b3;
      out[col * 4 + 2] = a[2] * b0 + a[6] * b1 + a[10] * b2 + a[14] * b3;
      out[col * 4 + 3] = a[3] * b0 + a[7] * b1 + a[11] * b2 + a[15] * b3;
    }
    return out;
  }

  function isPowerOfTwo(v) {
    return v > 0 && (v & (v - 1)) === 0;
  }

  function nearestPowerOfTwo(v, maxSize) {
    let p = 1;
    while (p < v && p < maxSize) p <<= 1;
    return Math.min(p, maxSize);
  }

  // ── GLSL Shaders ───────────────────────────────────────────────────────────
  const CAR_VERT_SRC = `
    precision highp float;
    attribute vec3 aPosition;
    attribute vec3 aNormal;
    attribute vec2 aUv;

    uniform mat4 uViewProj;

    varying vec3 vWorldPos;
    varying vec3 vNormal;
    varying vec2 vUv;

    void main() {
      vWorldPos = aPosition;
      vNormal = aNormal;
      vUv = aUv;
      gl_Position = uViewProj * vec4(aPosition, 1.0);
    }
  `;

  const CAR_FRAG_SRC = `
    precision highp float;

    varying vec3 vWorldPos;
    varying vec3 vNormal;
    varying vec2 vUv;

    uniform vec3 uCameraPos;
    uniform float uRole;       // 0=skin, 1=chassis, 2=glass, 3=other
    uniform float uHasDecal;   // 0.0 or 1.0
    uniform float uHasLogo;    // 0.0 or 1.0
    uniform vec4 uLogoRect;    // centerU, centerV, halfW, halfH in UV1
    uniform float uFinish;     // 0.0=matte/painted, 1.0=metallic/gloss
    uniform float uFloorY;
    uniform sampler2D uDecalTex;
    uniform sampler2D uLogoTex;

    // Procedural studio softbox environment reflection
    vec3 sampleStudioEnv(vec3 R, float roughness) {
      float up = clamp(R.y * 0.5 + 0.5, 0.0, 1.0);
      vec3 groundCol = vec3(0.05, 0.06, 0.10);
      vec3 horizonCol = vec3(0.14, 0.19, 0.28);
      vec3 zenithCol = vec3(0.26, 0.34, 0.48);

      vec3 env = mix(groundCol, horizonCol, smoothstep(0.32, 0.52, up));
      env = mix(env, zenithCol, smoothstep(0.50, 0.92, up));

      // Overhead studio softbox strip
      float stripSharp = mix(0.06, 0.28, roughness);
      float topStrip = smoothstep(0.62 - stripSharp, 0.86, R.y)
                     * (1.0 - smoothstep(0.35, 0.85, abs(R.x)));
      env += vec3(0.95, 0.97, 1.0) * topStrip * mix(0.85, 0.28, roughness);

      // Cool cyan rim light panel on back-left
      float cyanPanel = smoothstep(0.42, 0.92, dot(R, normalize(vec3(-0.78, 0.32, -0.54))));
      env += vec3(0.0, 0.83, 1.0) * pow(cyanPanel, mix(3.5, 1.4, roughness)) * mix(0.65, 0.25, roughness);

      // Warm key highlight strip front-right
      float keyPanel = smoothstep(0.50, 0.94, dot(R, normalize(vec3(0.64, 0.56, 0.52))));
      env += vec3(1.0, 0.96, 0.90) * pow(keyPanel, mix(5.0, 1.8, roughness)) * mix(0.70, 0.24, roughness);

      // Subtle horizon cyan accent band
      float horizBand = exp(-pow((R.y - 0.06) * mix(9.0, 3.5, roughness), 2.0));
      env += vec3(0.10, 0.48, 0.68) * horizBand * 0.28;

      return env;
    }

    // Procedural dark carbon weave when no custom decal is selected
    vec3 sampleCarbonDefault(vec2 uv, vec3 pos) {
      vec2 p = pos.xz * 26.0 + uv * 18.0;
      float diagA = sin((p.x + p.y) * 3.14159);
      float diagB = sin((p.x - p.y) * 3.14159);
      float weave = smoothstep(-0.2, 0.2, diagA * diagB);
      vec3 darkFiber = vec3(0.095, 0.115, 0.175);
      vec3 lightFiber = vec3(0.155, 0.190, 0.275);
      vec3 base = mix(darkFiber, lightFiber, weave * 0.72);
      // Subtle tech accent pinstripe along hood/roof center
      float centerLine = exp(-pow(pos.x * 24.0, 2.0)) * 0.06;
      return base + vec3(0.0, 0.72, 0.95) * centerLine;
    }

    vec3 toneMapFilmic(vec3 c) {
      // Gentle shoulder curve keeping vibrant decal colors faithful
      return (c * (2.51 * c + 0.03)) / (c * (2.43 * c + 0.59) + 0.14);
    }

    void main() {
      vec3 N = normalize(vNormal);
      if (!gl_FrontFacing) N = -N;

      vec3 V = normalize(uCameraPos - vWorldPos);
      float NdotV = max(dot(N, V), 0.001);
      vec3 R = reflect(-V, N);

      // Material parameters by role
      vec3 albedo = vec3(0.145, 0.165, 0.22);
      float metallic = 0.15;
      float roughness = 0.42;
      float clearcoat = 0.15;
      float fresnelStrength = 0.25;

      if (uRole < 0.5) {
        // SKIN (paintable decal body)
        if (uHasDecal > 0.5) {
          vec4 tex = texture2D(uDecalTex, vUv);
          albedo = mix(vec3(0.10, 0.12, 0.18), tex.rgb, tex.a);
        } else {
          albedo = sampleCarbonDefault(vUv, vWorldPos);
        }

        if (uHasLogo > 0.5 && vNormal.y > 0.35 && vWorldPos.z > 0.08) {
          float lu = 0.5 - (vUv.x - uLogoRect.x) / (2.0 * uLogoRect.z);
          float lv = 0.5 + (vUv.y - uLogoRect.y) / (2.0 * uLogoRect.w);
          if (lu >= 0.0 && lu <= 1.0 && lv >= 0.0 && lv <= 1.0) {
            vec4 logoSample = texture2D(uLogoTex, vec2(lu, lv));
            albedo = mix(albedo, logoSample.rgb, logoSample.a);
          }
        }

        if (uFinish > 0.5) {
          // Metallic / high-gloss showroom finish
          metallic = 0.62;
          roughness = 0.18;
          clearcoat = 0.92;
          fresnelStrength = 0.65;
        } else {
          // Clean painted clearcoat (matte/satin automotive paint)
          metallic = 0.10;
          roughness = 0.34;
          clearcoat = 0.45;
          fresnelStrength = 0.34;
        }
      } else if (uRole < 1.5) {
        // CHASSIS (#1c202c dark satin metallic trim)
        albedo = vec3(0.110, 0.125, 0.173);
        metallic = 0.42;
        roughness = 0.46;
        clearcoat = 0.12;
        fresnelStrength = 0.28;
      } else if (uRole < 2.5) {
        // GLASS (#0d1526 tinted reflective windshield)
        albedo = vec3(0.051, 0.082, 0.149);
        metallic = 0.18;
        roughness = 0.08;
        clearcoat = 1.0;
        fresnelStrength = 0.88;
      } else {
        // OTHER (#252a38 neutral dark gunmetal)
        albedo = vec3(0.145, 0.165, 0.220);
        metallic = 0.32;
        roughness = 0.50;
        clearcoat = 0.10;
        fresnelStrength = 0.22;
      }

      // Convert albedo slightly toward linear for cleaner lighting math
      vec3 linAlbedo = pow(max(albedo, vec3(0.0)), vec3(1.85));

      // 3-Point Studio Lights
      vec3 keyDir  = normalize(vec3( 2.2, 3.1,  2.4));
      vec3 rimDir  = normalize(vec3(-2.6, 1.4, -2.2));
      vec3 fillDir = normalize(vec3(-2.0, 0.9,  2.0));

      vec3 keyCol  = vec3(1.00, 0.98, 0.94) * 1.18;
      vec3 rimCol  = vec3(0.22, 0.84, 1.00) * 0.82;
      vec3 fillCol = vec3(1.00, 0.89, 0.78) * 0.44;

      // Soft wrapped diffuse so decals stay readable around curves
      float diffKey  = max((dot(N, keyDir)  + 0.18) / 1.18, 0.0);
      float diffRim  = max(dot(N, rimDir), 0.0);
      float diffFill = max((dot(N, fillDir) + 0.22) / 1.22, 0.0);

      // Hemisphere studio ambient
      float hemiMix = clamp(N.y * 0.5 + 0.5, 0.0, 1.0);
      vec3 ambient = mix(vec3(0.11, 0.13, 0.19), vec3(0.34, 0.40, 0.52), hemiMix);

      // Subtle underbody ambient occlusion near showroom floor
      float underAO = smoothstep(uFloorY - 0.05, uFloorY + 0.36, vWorldPos.y);
      float ao = mix(0.56, 1.0, underAO);

      vec3 diffuseContrib = linAlbedo * (1.0 - metallic * 0.55)
                          * (ambient * 0.88 + keyCol * diffKey + fillCol * diffFill + rimCol * diffRim * 0.35);

      // Blinn-Phong dual-lobe specular (base + clearcoat)
      vec3 Hkey  = normalize(keyDir + V);
      vec3 Hrim  = normalize(rimDir + V);
      vec3 Hfill = normalize(fillDir + V);

      float specExp = mix(110.0, 14.0, roughness);
      float specKey  = pow(max(dot(N, Hkey),  0.0), specExp);
      float specRim  = pow(max(dot(N, Hrim),  0.0), specExp * 0.65);
      float specFill = pow(max(dot(N, Hfill), 0.0), specExp * 0.45);

      vec3 specTint = mix(vec3(1.0), linAlbedo * 1.35 + vec3(0.15), metallic);
      vec3 specContrib = specTint * (keyCol * specKey * 0.65 + fillCol * specFill * 0.25)
                       + rimCol * specRim * 0.48;

      // Clearcoat crisp highlight
      float coatSpec = pow(max(dot(N, Hkey), 0.0), 140.0) * clearcoat * 0.58;
      float coatRim  = pow(max(dot(N, Hrim), 0.0), 80.0)  * clearcoat * 0.32;

      // Schlick Fresnel + Procedural Studio Env Reflection
      float fresnel = pow(1.0 - NdotV, 4.0);
      vec3 envRefl = sampleStudioEnv(R, roughness);
      float reflWeight = mix(0.06, 0.48, metallic) + fresnel * fresnelStrength;
      vec3 reflContrib = envRefl * mix(vec3(1.0), linAlbedo * 1.2 + vec3(0.2), metallic * 0.65) * reflWeight;

      // Crisp cyan rim silhouette glow
      vec3 rimGlow = vec3(0.10, 0.78, 1.0) * pow(1.0 - NdotV, 3.2) * (0.14 + 0.22 * clearcoat);

      vec3 color = (diffuseContrib + specContrib + reflContrib + vec3(coatSpec) + rimCol * coatRim + rimGlow) * ao;

      // Filmic tone-mapping + gamma restore
      color = toneMapFilmic(color * 1.12);
      color = pow(max(color, vec3(0.0)), vec3(1.0 / 2.05));

      gl_FragColor = vec4(color, 1.0);
    }
  `;

  const FLOOR_VERT_SRC = `
    precision highp float;
    attribute vec3 aPosition;
    uniform mat4 uViewProj;
    varying vec2 vXZ;

    void main() {
      vXZ = aPosition.xz;
      gl_Position = uViewProj * vec4(aPosition, 1.0);
    }
  `;

  const FLOOR_FRAG_SRC = `
    precision highp float;
    varying vec2 vXZ;

    uniform vec2 uFootprint; // halfWidth, halfLength

    void main() {
      float dist = length(vXZ);
      float radialFade = 1.0 - smoothstep(0.95, 2.75, dist);
      if (radialFade <= 0.002) discard;

      // Soft contact shadow directly under the car body
      vec2 normP = vXZ / max(uFootprint * 1.18, vec2(0.25));
      float ellipse = length(normP);
      float contactShadow = 1.0 - smoothstep(0.22, 1.25, ellipse);

      // Subtle cyan showroom spotlight ring
      float glow = exp(-dist * dist * 0.95);
      float ring = exp(-pow((dist - 1.28) * 9.0, 2.0));

      // Ultra-fine perspective showroom grid
      vec2 gridUv = vXZ * 4.5;
      vec2 gridCell = abs(fract(gridUv - 0.5) - 0.5) / max(vec2(0.035), vec2(0.035));
      float line = 1.0 - min(min(gridCell.x, gridCell.y), 1.0);
      float gridAlpha = line * 0.14 * (1.0 - smoothstep(0.55, 2.35, dist));

      vec3 floorCol = vec3(0.04, 0.06, 0.11);
      floorCol += vec3(0.00, 0.72, 0.96) * (glow * 0.13 + ring * 0.18 + gridAlpha * 0.95);
      floorCol = mix(floorCol, vec3(0.015, 0.02, 0.035), contactShadow * 0.88);

      float alpha = clamp(contactShadow * 0.76 + glow * 0.24 + ring * 0.22 + gridAlpha, 0.0, 0.92) * radialFade;
      gl_FragColor = vec4(floorCol, alpha);
    }
  `;

  // ── Camera Presets ─────────────────────────────────────────────────────────
  const CAMERA_PRESETS = {
    hero: { yaw: 0.62, pitch: 0.30, dist: 2.38 },
    side: { yaw: Math.PI * 0.5, pitch: 0.14, dist: 2.48 },
    top:  { yaw: 0.02, pitch: 1.32, dist: 2.60 },
    rear: { yaw: Math.PI + 0.48, pitch: 0.28, dist: 2.38 },
  };

  const ROLE_MAP = {
    skin: 0,
    chassis: 1,
    glass: 2,
    other: 3,
  };

  // ── DecalCarViewer3D Class ─────────────────────────────────────────────────
  class DecalCarViewer3D {
    /**
     * @param {HTMLCanvasElement} canvas
     * @param {object} [options]
     * @param {function} [options.onLoadingChange]  (loading: boolean, message?: string) => void
     * @param {function} [options.onError]          (errorMessage: string | null) => void
     * @param {function} [options.onViewChange]     (presetName: string | null) => void
     * @param {function} [options.onAutoRotateChange] (enabled: boolean) => void
     */
    constructor(canvas, options = {}) {
      this.canvas = canvas;
      this.opts = options;
      this._disposed = false;
      this._visible = true;
      this._dirty = true;
      this._rafId = null;
      this._lastFrameTime = 0;

      // Camera orbit state (smooth damped)
      this._yaw = CAMERA_PRESETS.hero.yaw;
      this._pitch = CAMERA_PRESETS.hero.pitch;
      this._dist = CAMERA_PRESETS.hero.dist;
      this._targetYaw = this._yaw;
      this._targetPitch = this._pitch;
      this._targetDist = this._dist;
      this._activePreset = "hero";

      // Auto-rotate state
      this._autoRotate = true;
      this._autoRotateSpeed = 0.26; // rad/s gentle showroom spin
      this._isDragging = false;
      this._dragLastX = 0;
      this._dragLastY = 0;
      this._resumeSpinAfter = 0;

      // Material & decal state
      this._finish = "matte";
      this._hasDecal = false;
      this._decalUrl = null;
      this._texLoadSeq = 0;
      this._logoTex = null;
      this._hasLogo = false;
      this._logoUrl = null;
      this._logoLoadSeq = 0;
      // UE3 / PIL PNG convention: v=0 is TOP of PNG, v=1 is BOTTOM -> UNPACK_FLIP_Y_WEBGL = false
      this._flipY = false;

      // Mesh state & cache
      this._meshCache = new Map();
      this._meshLoadSeq = 0;
      this._currentMeshKey = null;
      this._sections = [];
      this._floorY = -0.45;
      this._footprint = [0.55, 0.92];

      // WebGL init
      this.gl = this._initGL();
      if (!this.gl) {
        this.opts.onError?.("WebGL não disponível neste sistema.");
        return;
      }

      this._initShaders();
      this._initFloorGeometry();
      this._initDecalTexture();
      this._bindEvents();
      this._resize();
      this._scheduleRender();
    }

    _initGL() {
      const attrs = {
        alpha: true,
        antialias: true,
        depth: true,
        powerPreference: "high-performance",
        preserveDrawingBuffer: false,
      };
      const gl = this.canvas.getContext("webgl", attrs)
              || this.canvas.getContext("experimental-webgl", attrs);
      if (!gl) return null;

      this._extUint = gl.getExtension("OES_element_index_uint");
      this._extAniso = gl.getExtension("EXT_texture_filter_anisotropic")
                    || gl.getExtension("WEBKIT_EXT_texture_filter_anisotropic")
                    || gl.getExtension("MOZ_EXT_texture_filter_anisotropic");
      this._maxAniso = this._extAniso
        ? Math.min(8, gl.getParameter(this._extAniso.MAX_TEXTURE_MAX_ANISOTROPY_EXT) || 4)
        : 1;
      this._maxTexSize = Math.min(2048, gl.getParameter(gl.MAX_TEXTURE_SIZE) || 2048);

      gl.enable(gl.DEPTH_TEST);
      gl.depthFunc(gl.LEQUAL);
      // Keep backface culling disabled because RL car body panels/spoilers are single-sided thin shells
      gl.disable(gl.CULL_FACE);
      gl.clearColor(0.0, 0.0, 0.0, 0.0);
      return gl;
    }

    _compileShader(type, src) {
      const gl = this.gl;
      const sh = gl.createShader(type);
      gl.shaderSource(sh, src);
      gl.compileShader(sh);
      if (!gl.getShaderParameter(sh, gl.COMPILE_STATUS)) {
        const err = gl.getShaderInfoLog(sh);
        gl.deleteShader(sh);
        throw new Error(`Shader compile error: ${err}`);
      }
      return sh;
    }

    _linkProgram(vsSrc, fsSrc) {
      const gl = this.gl;
      const vs = this._compileShader(gl.VERTEX_SHADER, vsSrc);
      const fs = this._compileShader(gl.FRAGMENT_SHADER, fsSrc);
      const prog = gl.createProgram();
      gl.attachShader(prog, vs);
      gl.attachShader(prog, fs);
      gl.linkProgram(prog);
      gl.deleteShader(vs);
      gl.deleteShader(fs);
      if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) {
        const err = gl.getProgramInfoLog(prog);
        gl.deleteProgram(prog);
        throw new Error(`Program link error: ${err}`);
      }
      return prog;
    }

    _initShaders() {
      const gl = this.gl;
      this._carProg = this._linkProgram(CAR_VERT_SRC, CAR_FRAG_SRC);
      this._carLoc = {
        aPosition:  gl.getAttribLocation(this._carProg, "aPosition"),
        aNormal:    gl.getAttribLocation(this._carProg, "aNormal"),
        aUv:        gl.getAttribLocation(this._carProg, "aUv"),
        uViewProj:  gl.getUniformLocation(this._carProg, "uViewProj"),
        uCameraPos: gl.getUniformLocation(this._carProg, "uCameraPos"),
        uRole:      gl.getUniformLocation(this._carProg, "uRole"),
        uHasDecal:  gl.getUniformLocation(this._carProg, "uHasDecal"),
        uHasLogo:   gl.getUniformLocation(this._carProg, "uHasLogo"),
        uLogoRect:  gl.getUniformLocation(this._carProg, "uLogoRect"),
        uFinish:    gl.getUniformLocation(this._carProg, "uFinish"),
        uFloorY:    gl.getUniformLocation(this._carProg, "uFloorY"),
        uDecalTex:  gl.getUniformLocation(this._carProg, "uDecalTex"),
        uLogoTex:   gl.getUniformLocation(this._carProg, "uLogoTex"),
      };

      this._floorProg = this._linkProgram(FLOOR_VERT_SRC, FLOOR_FRAG_SRC);
      this._floorLoc = {
        aPosition:  gl.getAttribLocation(this._floorProg, "aPosition"),
        uViewProj:  gl.getUniformLocation(this._floorProg, "uViewProj"),
        uFootprint: gl.getUniformLocation(this._floorProg, "uFootprint"),
      };
    }

    _initFloorGeometry() {
      const gl = this.gl;
      this._floorBuf = gl.createBuffer();
      this._updateFloorBuffer();
    }

    _updateFloorBuffer() {
      if (!this.gl || !this._floorBuf) return;
      const gl = this.gl;
      const s = 3.0;
      const y = this._floorY;
      const verts = new Float32Array([
        -s, y, -s,
         s, y, -s,
         s, y,  s,
        -s, y, -s,
         s, y,  s,
        -s, y,  s,
      ]);
      gl.bindBuffer(gl.ARRAY_BUFFER, this._floorBuf);
      gl.bufferData(gl.ARRAY_BUFFER, verts, gl.STATIC_DRAW);
    }

    _initDecalTexture() {
      const gl = this.gl;
      this._decalTex = gl.createTexture();
      gl.bindTexture(gl.TEXTURE_2D, this._decalTex);
      // 1x1 neutral fallback pixel
      gl.texImage2D(
        gl.TEXTURE_2D, 0, gl.RGBA, 1, 1, 0, gl.RGBA, gl.UNSIGNED_BYTE,
        new Uint8Array([24, 28, 42, 255])
      );
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);

      this._logoTex = gl.createTexture();
      gl.bindTexture(gl.TEXTURE_2D, this._logoTex);
      // 1x1 transparent fallback pixel for TrimSheet hood logo
      gl.texImage2D(
        gl.TEXTURE_2D, 0, gl.RGBA, 1, 1, 0, gl.RGBA, gl.UNSIGNED_BYTE,
        new Uint8Array([0, 0, 0, 0])
      );
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
    }

    _bindEvents() {
      const canvas = this.canvas;

      this._onPointerDown = (e) => {
        if (e.button !== 0) return;
        this._isDragging = true;
        this._dragLastX = e.clientX;
        this._dragLastY = e.clientY;
        canvas.setPointerCapture?.(e.pointerId);
        canvas.classList.add("dragging");
        if (this._activePreset !== null) {
          this._activePreset = null;
          this.opts.onViewChange?.(null);
        }
        this._dirty = true;
        this._scheduleRender();
      };

      this._onPointerMove = (e) => {
        if (!this._isDragging) return;
        const dx = e.clientX - this._dragLastX;
        const dy = e.clientY - this._dragLastY;
        this._dragLastX = e.clientX;
        this._dragLastY = e.clientY;

        this._targetYaw -= dx * 0.0085;
        this._targetPitch = Math.max(-0.10, Math.min(1.36, this._targetPitch + dy * 0.0075));
        this._dirty = true;
        this._scheduleRender();
      };

      this._onPointerUp = (e) => {
        if (!this._isDragging) return;
        this._isDragging = false;
        canvas.releasePointerCapture?.(e.pointerId);
        canvas.classList.remove("dragging");
        this._resumeSpinAfter = performance.now() + 1400;
        this._dirty = true;
        this._scheduleRender();
      };

      this._onWheel = (e) => {
        e.preventDefault();
        const factor = 1.0 + Math.sign(e.deltaY) * Math.min(Math.abs(e.deltaY) * 0.0014, 0.16);
        this._targetDist = Math.max(1.42, Math.min(4.2, this._targetDist * factor));
        this._dirty = true;
        this._scheduleRender();
      };

      this._onDblClick = (e) => {
        e.preventDefault();
        this.resetCamera();
      };

      canvas.addEventListener("pointerdown", this._onPointerDown);
      canvas.addEventListener("pointermove", this._onPointerMove);
      canvas.addEventListener("pointerup", this._onPointerUp);
      canvas.addEventListener("pointercancel", this._onPointerUp);
      canvas.addEventListener("wheel", this._onWheel, { passive: false });
      canvas.addEventListener("dblclick", this._onDblClick);

      if (typeof ResizeObserver !== "undefined") {
        this._resizeObserver = new ResizeObserver(() => this._resize());
        this._resizeObserver.observe(canvas.parentElement || canvas);
      }
      this._onWindowResize = () => this._resize();
      window.addEventListener("resize", this._onWindowResize);
    }

    _resize() {
      if (!this.gl || this._disposed) return;
      const parent = this.canvas.parentElement || this.canvas;
      const rect = parent.getBoundingClientRect();
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      const w = Math.max(0, Math.round(rect.width * dpr));
      const h = Math.max(0, Math.round(rect.height * dpr));
      if (w === 0 || h === 0) return;
      if (this.canvas.width !== w || this.canvas.height !== h) {
        this.canvas.width = w;
        this.canvas.height = h;
        this.gl.viewport(0, 0, w, h);
        this._dirty = true;
        this._scheduleRender();
      }
    }

    // ── Public API ───────────────────────────────────────────────────────────

    setVisible(visible) {
      this._visible = Boolean(visible);
      if (this._visible) {
        this._resize();
        this._dirty = true;
        this._lastFrameTime = performance.now();
        this._scheduleRender();
      } else if (this._rafId !== null) {
        cancelAnimationFrame(this._rafId);
        this._rafId = null;
      }
    }

    setFinish(mode) {
      this._finish = (mode === "metallic") ? "metallic" : "matte";
      this._dirty = true;
      this._scheduleRender();
    }

    setView(presetName) {
      const p = CAMERA_PRESETS[presetName] || CAMERA_PRESETS.hero;
      // Pick closest equivalent yaw modulo 2*PI so transitions never spin wildly
      const twoPi = Math.PI * 2;
      let delta = ((p.yaw - this._yaw) % twoPi + twoPi * 1.5) % twoPi - Math.PI;
      this._targetYaw = this._yaw + delta;
      this._targetPitch = p.pitch;
      this._targetDist = p.dist;
      this._activePreset = presetName in CAMERA_PRESETS ? presetName : "hero";
      // Pause auto-rotate when inspecting fixed orthographic-like angles so it doesn't drift away
      if (presetName !== "hero" && this._autoRotate) {
        this.setAutoRotate(false);
      }
      this.opts.onViewChange?.(this._activePreset);
      this._dirty = true;
      this._scheduleRender();
    }

    resetCamera() {
      this.setView("hero");
    }

    setAutoRotate(enabled) {
      this._autoRotate = Boolean(enabled);
      this._resumeSpinAfter = 0;
      this.opts.onAutoRotateChange?.(this._autoRotate);
      this._dirty = true;
      this._scheduleRender();
    }

    toggleAutoRotate() {
      this.setAutoRotate(!this._autoRotate);
      return this._autoRotate;
    }

    getAutoRotate() {
      return this._autoRotate;
    }

    setDecalTexture(imgUrl) {
      this._decalUrl = imgUrl || null;
      const seq = ++this._texLoadSeq;

      if (!imgUrl || !this.gl) {
        this._hasDecal = false;
        this._dirty = true;
        this._scheduleRender();
        return;
      }

      const img = new Image();
      img.crossOrigin = "anonymous";
      img.onload = () => {
        if (this._disposed || seq !== this._texLoadSeq || !this.gl) return;
        this._uploadDecalImage(img);
        this._hasDecal = true;
        this._dirty = true;
        this._scheduleRender();
      };
      img.onerror = () => {
        if (this._disposed || seq !== this._texLoadSeq) return;
        this._hasDecal = false;
        this._dirty = true;
        this._scheduleRender();
      };
      img.src = imgUrl;
    }

    _uploadDecalImage(img) {
      const gl = this.gl;
      let source = img;
      const w = img.naturalWidth || img.width;
      const h = img.naturalHeight || img.height;

      // Guarantee power-of-two texture <= maxTexSize so mipmaps + REPEAT + anisotropy always work
      if (!isPowerOfTwo(w) || !isPowerOfTwo(h) || w > this._maxTexSize || h > this._maxTexSize) {
        const tw = nearestPowerOfTwo(w, this._maxTexSize);
        const th = nearestPowerOfTwo(h, this._maxTexSize);
        const off = document.createElement("canvas");
        off.width = tw;
        off.height = th;
        const ctx = off.getContext("2d");
        ctx.drawImage(img, 0, 0, tw, th);
        source = off;
      }

      gl.bindTexture(gl.TEXTURE_2D, this._decalTex);
      gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, this._flipY ? 1 : 0);
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, source);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.REPEAT);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.REPEAT);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR_MIPMAP_LINEAR);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
      if (this._extAniso) {
        gl.texParameterf(gl.TEXTURE_2D, this._extAniso.TEXTURE_MAX_ANISOTROPY_EXT, this._maxAniso);
      }
      gl.generateMipmap(gl.TEXTURE_2D);
    }

    setLogoTexture(imgUrl) {
      this._logoUrl = imgUrl || null;
      const seq = ++this._logoLoadSeq;

      if (!imgUrl || !this.gl) {
        this._hasLogo = false;
        this._dirty = true;
        this._scheduleRender();
        return;
      }

      const img = new Image();
      img.crossOrigin = "anonymous";
      img.onload = () => {
        if (this._disposed || seq !== this._logoLoadSeq || !this.gl) return;
        this._uploadLogoImage(img);
        this._hasLogo = true;
        this._dirty = true;
        this._scheduleRender();
      };
      img.onerror = () => {
        if (this._disposed || seq !== this._logoLoadSeq) return;
        this._hasLogo = false;
        this._dirty = true;
        this._scheduleRender();
      };
      img.src = imgUrl;
    }

    _uploadLogoImage(img) {
      const gl = this.gl;
      let source = img;
      const w = img.naturalWidth || img.width;
      const h = img.naturalHeight || img.height;

      if (!isPowerOfTwo(w) || !isPowerOfTwo(h) || w > this._maxTexSize || h > this._maxTexSize) {
        const tw = nearestPowerOfTwo(w, this._maxTexSize);
        const th = nearestPowerOfTwo(h, this._maxTexSize);
        const off = document.createElement("canvas");
        off.width = tw;
        off.height = th;
        const ctx = off.getContext("2d");
        ctx.drawImage(img, 0, 0, tw, th);
        source = off;
      }

      gl.bindTexture(gl.TEXTURE_2D, this._logoTex);
      gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, this._flipY ? 1 : 0);
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, source);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR_MIPMAP_LINEAR);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
      if (this._extAniso) {
        gl.texParameterf(gl.TEXTURE_2D, this._extAniso.TEXTURE_MAX_ANISOTROPY_EXT, this._maxAniso);
      }
      gl.generateMipmap(gl.TEXTURE_2D);
    }

    async loadCar(templateId, pkgDir) {
      if (!this.gl || this._disposed) return;
      if (!templateId) return;

      const cacheKey = `${pkgDir || ""}::${templateId}`;
      if (cacheKey === this._currentMeshKey && this._sections.length > 0) {
        this.opts.onError?.(null);
        this._dirty = true;
        this._scheduleRender();
        return;
      }

      const seq = ++this._meshLoadSeq;
      this.opts.onError?.(null);

      if (this._meshCache.has(cacheKey)) {
        this._buildMeshBuffers(this._meshCache.get(cacheKey));
        this._currentMeshKey = cacheKey;
        this._dirty = true;
        this._scheduleRender();
        return;
      }

      this.opts.onLoadingChange?.(true, templateId);
      try {
        const qs = new URLSearchParams({ template_id: templateId });
        if (pkgDir) qs.set("pkg_dir", pkgDir);
        const res = await fetch(`/api/custom-decal/car-mesh?${qs.toString()}`);
        const data = await res.json().catch(() => ({}));
        if (!res.ok || !data.ok) {
          throw new Error(data.error || `HTTP ${res.status}`);
        }
        if (this._disposed || seq !== this._meshLoadSeq) return;

        this._meshCache.set(cacheKey, data);
        this._buildMeshBuffers(data);
        this._currentMeshKey = cacheKey;
        this.opts.onError?.(null);
      } catch (err) {
        if (this._disposed || seq !== this._meshLoadSeq) return;
        this._clearMeshBuffers();
        this._currentMeshKey = null;
        this.opts.onError?.(err.message || "Falha ao carregar modelo 3D do carro.");
      } finally {
        if (!this._disposed && seq === this._meshLoadSeq) {
          this.opts.onLoadingChange?.(false);
          this._dirty = true;
          this._scheduleRender();
        }
      }
    }

    _clearMeshBuffers() {
      if (!this.gl) return;
      const gl = this.gl;
      for (const sec of this._sections) {
        if (sec.posBuf) gl.deleteBuffer(sec.posBuf);
        if (sec.normBuf) gl.deleteBuffer(sec.normBuf);
        if (sec.uvBuf) gl.deleteBuffer(sec.uvBuf);
        if (sec.idxBuf) gl.deleteBuffer(sec.idxBuf);
      }
      this._sections = [];
    }

    _convertAxis(x, y, z, upAxis, fwdAxis, mirrorRight) {
      // Canonical WebGL showroom space (right-handed): +Y up, +Z forward (nose), +X left (driver side)
      if (upAxis === "z" && fwdAxis === "x") {
        // core/car_mesh.py outputs right-handed (+X fwd, +Y left, +Z up).
        // Pure rotation (+Y, +Z, +X) has det = +1, preserving outward CCW winding & non-mirrored decals.
        return [mirrorRight ? -y : y, z, x];
      }
      if (upAxis === "z" && fwdAxis === "y") {
        return [mirrorRight ? x : -x, z, y];
      }
      if (upAxis === "y" && fwdAxis === "x") {
        return [mirrorRight ? -z : z, y, x];
      }
      // Default Y-up, Z-forward
      return [mirrorRight ? -x : x, y, z];
    }

    _buildMeshBuffers(data) {
      const gl = this.gl;
      this._clearMeshBuffers();

      const rawSections = Array.isArray(data.sections) ? data.sections : [];
      if (!rawSections.length) return;

      const upAxis = (data.up_axis || "z").toLowerCase();
      const fwdAxis = (data.forward_axis || "x").toLowerCase();
      // core/car_mesh.py already outputs right-handed coords (+X fwd, +Y left, +Z up).
      // Only mirror if an input explicitly declares left-handed coords.
      const mirrorRight = data.handedness === "left";

      // core/car_mesh.py outputs top-left PNG UV coords (uv_v_origin: "top", v=0 top -> UNPACK_FLIP_Y_WEBGL=false)
      const nextFlipY = data.uv_v_origin === "bottom" || data.uv_origin === "bottom_left" || data.uv_flip_y === true;
      if (nextFlipY !== this._flipY) {
        this._flipY = nextFlipY;
        if (this._decalUrl) this.setDecalTexture(this._decalUrl);
        if (this._logoUrl) this.setLogoTexture(this._logoUrl);
      }

      // First pass: convert all positions to canonical space & compute exact bounds
      let minX = Infinity, minY = Infinity, minZ = Infinity;
      let maxX = -Infinity, maxY = -Infinity, maxZ = -Infinity;

      const converted = [];
      for (const sec of rawSections) {
        const rawPos = sec.positions || [];
        const rawNorm = sec.normals || [];
        const rawUv = sec.uvs || [];
        const rawIdx = sec.indices || [];
        const vCount = Math.floor(rawPos.length / 3);
        if (vCount === 0 || rawIdx.length < 3) continue;

        const pos = new Float32Array(vCount * 3);
        const norm = new Float32Array(vCount * 3);
        const uv = new Float32Array(vCount * 2);

        for (let i = 0; i < vCount; i++) {
          const [cx, cy, cz] = this._convertAxis(
            rawPos[i * 3], rawPos[i * 3 + 1], rawPos[i * 3 + 2],
            upAxis, fwdAxis, mirrorRight
          );
          pos[i * 3] = cx;
          pos[i * 3 + 1] = cy;
          pos[i * 3 + 2] = cz;
          if (cx < minX) minX = cx; if (cx > maxX) maxX = cx;
          if (cy < minY) minY = cy; if (cy > maxY) maxY = cy;
          if (cz < minZ) minZ = cz; if (cz > maxZ) maxZ = cz;

          if (rawNorm.length >= (i + 1) * 3) {
            const [nx, ny, nz] = this._convertAxis(
              rawNorm[i * 3], rawNorm[i * 3 + 1], rawNorm[i * 3 + 2],
              upAxis, fwdAxis, mirrorRight
            );
            const nLen = Math.hypot(nx, ny, nz) || 1.0;
            norm[i * 3] = nx / nLen;
            norm[i * 3 + 1] = ny / nLen;
            norm[i * 3 + 2] = nz / nLen;
          } else {
            norm[i * 3] = 0; norm[i * 3 + 1] = 1; norm[i * 3 + 2] = 0;
          }

          if (rawUv.length >= (i + 1) * 2) {
            uv[i * 2] = rawUv[i * 2];
            uv[i * 2 + 1] = rawUv[i * 2 + 1];
          }
        }

        converted.push({
          name: sec.name || "",
          role: ROLE_MAP[sec.role] !== undefined ? ROLE_MAP[sec.role] : ROLE_MAP.other,
          pos,
          norm,
          uv,
          rawIdx,
          vCount,
        });
      }

      if (!converted.length || !isFinite(minX)) return;

      const centerX = (minX + maxX) * 0.5;
      const centerY = (minY + maxY) * 0.5;
      const centerZ = (minZ + maxZ) * 0.5;
      const halfX = (maxX - minX) * 0.5;
      const halfY = (maxY - minY) * 0.5;
      const halfZ = (maxZ - minZ) * 0.5;
      const radius = Math.hypot(halfX, halfY, halfZ) || 1.0;
      const scale = 1.05 / radius;

      // Ground showroom floor slightly below car body bottom (leaving room for wheel clearance)
      this._floorY = (minY - centerY) * scale - 0.11;
      this._footprint = [
        Math.max(0.28, halfX * scale),
        Math.max(0.45, halfZ * scale),
      ];
      this._updateFloorBuffer();

      // Second pass: normalize positions and upload GPU buffers
      for (const item of converted) {
        const { pos, norm, uv, rawIdx, vCount } = item;
        for (let i = 0; i < vCount; i++) {
          pos[i * 3]     = (pos[i * 3]     - centerX) * scale;
          pos[i * 3 + 1] = (pos[i * 3 + 1] - centerY) * scale;
          pos[i * 3 + 2] = (pos[i * 3 + 2] - centerZ) * scale;
        }

        const posBuf = gl.createBuffer();
        gl.bindBuffer(gl.ARRAY_BUFFER, posBuf);
        gl.bufferData(gl.ARRAY_BUFFER, pos, gl.STATIC_DRAW);

        const normBuf = gl.createBuffer();
        gl.bindBuffer(gl.ARRAY_BUFFER, normBuf);
        gl.bufferData(gl.ARRAY_BUFFER, norm, gl.STATIC_DRAW);

        const uvBuf = gl.createBuffer();
        gl.bindBuffer(gl.ARRAY_BUFFER, uvBuf);
        gl.bufferData(gl.ARRAY_BUFFER, uv, gl.STATIC_DRAW);

        const useUint32 = vCount > 65535 && Boolean(this._extUint);
        const idxArr = useUint32 ? new Uint32Array(rawIdx) : new Uint16Array(rawIdx);
        const idxBuf = gl.createBuffer();
        gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, idxBuf);
        gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, idxArr, gl.STATIC_DRAW);

        this._sections.push({
          name: item.name,
          role: item.role,
          posBuf,
          normBuf,
          uvBuf,
          idxBuf,
          idxCount: idxArr.length,
          idxType: useUint32 ? gl.UNSIGNED_INT : gl.UNSIGNED_SHORT,
        });
      }
    }

    // ── Render Loop ──────────────────────────────────────────────────────────

    _scheduleRender() {
      if (this._disposed || !this._visible || !this.gl) return;
      if (this._rafId !== null) return;
      this._lastFrameTime = performance.now();
      this._rafId = requestAnimationFrame((t) => this._tick(t));
    }

    _tick(now) {
      this._rafId = null;
      if (this._disposed || !this._visible || !this.gl) return;

      const dt = Math.min(Math.max((now - this._lastFrameTime) / 1000, 0.001), 0.05);
      this._lastFrameTime = now;

      let keepAnimating = false;

      // Gentle auto-rotate when enabled and not dragging
      if (this._autoRotate && !this._isDragging && now >= this._resumeSpinAfter) {
        this._targetYaw += this._autoRotateSpeed * dt;
        keepAnimating = true;
      } else if (this._autoRotate && !this._isDragging && now < this._resumeSpinAfter) {
        keepAnimating = true;
      }

      // Smooth damped camera interpolation
      const smooth = 1.0 - Math.exp(-10.5 * dt);
      const dyaw = this._targetYaw - this._yaw;
      const dpitch = this._targetPitch - this._pitch;
      const ddist = this._targetDist - this._dist;

      if (Math.abs(dyaw) > 1e-4 || Math.abs(dpitch) > 1e-4 || Math.abs(ddist) > 1e-4) {
        this._yaw += dyaw * smooth;
        this._pitch += dpitch * smooth;
        this._dist += ddist * smooth;
        keepAnimating = true;
        this._dirty = true;
      } else {
        this._yaw = this._targetYaw;
        this._pitch = this._targetPitch;
        this._dist = this._targetDist;
      }

      if (this._dirty || keepAnimating) {
        this._renderFrame();
        this._dirty = false;
      }

      if (keepAnimating || this._isDragging) {
        this._rafId = requestAnimationFrame((t) => this._tick(t));
      }
    }

    _renderFrame() {
      const gl = this.gl;
      const w = this.canvas.width;
      const h = this.canvas.height;
      if (w === 0 || h === 0) return;

      gl.viewport(0, 0, w, h);
      gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);

      const cosP = Math.cos(this._pitch);
      const eye = [
        Math.sin(this._yaw) * cosP * this._dist,
        Math.sin(this._pitch) * this._dist + 0.04,
        Math.cos(this._yaw) * cosP * this._dist,
      ];
      const target = [0.0, -0.02, 0.0];
      const up = [0.0, 1.0, 0.0];

      const proj = mat4Perspective(38 * Math.PI / 180, w / h, 0.08, 40.0);
      const view = mat4LookAt(eye, target, up);
      const viewProj = mat4Multiply(proj, view);

      // 1. Draw car sections (opaque)
      if (this._sections.length > 0) {
        gl.disable(gl.BLEND);
        gl.depthMask(true);
        gl.useProgram(this._carProg);

        const loc = this._carLoc;
        gl.uniformMatrix4fv(loc.uViewProj, false, viewProj);
        gl.uniform3f(loc.uCameraPos, eye[0], eye[1], eye[2]);
        gl.uniform1f(loc.uHasDecal, this._hasDecal ? 1.0 : 0.0);
        gl.uniform1f(loc.uHasLogo, this._hasLogo ? 1.0 : 0.0);
        gl.uniform4f(loc.uLogoRect, 0.50, 0.80, 0.105, 0.095);
        gl.uniform1f(loc.uFinish, this._finish === "metallic" ? 1.0 : 0.0);
        gl.uniform1f(loc.uFloorY, this._floorY);

        gl.activeTexture(gl.TEXTURE0);
        gl.bindTexture(gl.TEXTURE_2D, this._decalTex);
        gl.uniform1i(loc.uDecalTex, 0);

        gl.activeTexture(gl.TEXTURE1);
        gl.bindTexture(gl.TEXTURE_2D, this._logoTex);
        gl.uniform1i(loc.uLogoTex, 1);

        gl.enableVertexAttribArray(loc.aPosition);
        gl.enableVertexAttribArray(loc.aNormal);
        gl.enableVertexAttribArray(loc.aUv);

        for (const sec of this._sections) {
          gl.uniform1f(loc.uRole, sec.role);

          gl.bindBuffer(gl.ARRAY_BUFFER, sec.posBuf);
          gl.vertexAttribPointer(loc.aPosition, 3, gl.FLOAT, false, 0, 0);

          gl.bindBuffer(gl.ARRAY_BUFFER, sec.normBuf);
          gl.vertexAttribPointer(loc.aNormal, 3, gl.FLOAT, false, 0, 0);

          gl.bindBuffer(gl.ARRAY_BUFFER, sec.uvBuf);
          gl.vertexAttribPointer(loc.aUv, 2, gl.FLOAT, false, 0, 0);

          gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, sec.idxBuf);
          gl.drawElements(gl.TRIANGLES, sec.idxCount, sec.idxType, 0);
        }

        gl.disableVertexAttribArray(loc.aPosition);
        gl.disableVertexAttribArray(loc.aNormal);
        gl.disableVertexAttribArray(loc.aUv);
      }

      // 2. Draw translucent showroom floor glow & contact shadow
      gl.enable(gl.BLEND);
      gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA);
      gl.depthMask(false);
      gl.useProgram(this._floorProg);

      const floc = this._floorLoc;
      gl.uniformMatrix4fv(floc.uViewProj, false, viewProj);
      gl.uniform2f(floc.uFootprint, this._footprint[0], this._footprint[1]);

      gl.bindBuffer(gl.ARRAY_BUFFER, this._floorBuf);
      gl.enableVertexAttribArray(floc.aPosition);
      gl.vertexAttribPointer(floc.aPosition, 3, gl.FLOAT, false, 0, 0);
      gl.drawArrays(gl.TRIANGLES, 0, 6);
      gl.disableVertexAttribArray(floc.aPosition);

      gl.depthMask(true);
      gl.disable(gl.BLEND);
    }

    dispose() {
      if (this._disposed) return;
      this._disposed = true;
      if (this._rafId !== null) {
        cancelAnimationFrame(this._rafId);
        this._rafId = null;
      }

      const canvas = this.canvas;
      if (canvas) {
        canvas.removeEventListener("pointerdown", this._onPointerDown);
        canvas.removeEventListener("pointermove", this._onPointerMove);
        canvas.removeEventListener("pointerup", this._onPointerUp);
        canvas.removeEventListener("pointercancel", this._onPointerUp);
        canvas.removeEventListener("wheel", this._onWheel);
        canvas.removeEventListener("dblclick", this._onDblClick);
      }
      if (this._resizeObserver) {
        this._resizeObserver.disconnect();
        this._resizeObserver = null;
      }
      if (this._onWindowResize) {
        window.removeEventListener("resize", this._onWindowResize);
      }

      if (this.gl) {
        const gl = this.gl;
        this._clearMeshBuffers();
        if (this._floorBuf) gl.deleteBuffer(this._floorBuf);
        if (this._decalTex) gl.deleteTexture(this._decalTex);
        if (this._logoTex) gl.deleteTexture(this._logoTex);
        if (this._carProg) gl.deleteProgram(this._carProg);
        if (this._floorProg) gl.deleteProgram(this._floorProg);
      }
      this._meshCache.clear();
    }
  }

  global.DecalCarViewer3D = DecalCarViewer3D;
})(window);
