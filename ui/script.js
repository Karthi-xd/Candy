// ---------------------------------------------------------------------------
// CANDY LINK (new) - receives live state from the Python side over WebSocket
//
// Python (core/ui_bridge.py) pushes JSON events:
//   {"type":"state","value":"idle"|"thinking"|"speaking"}
//   {"type":"assistant_delta","content":"..."}   (Candy is streaming a reply)
// The orb reads window.candyState every frame.
// ---------------------------------------------------------------------------
window.candyState = "idle";   // idle | listening | thinking | speaking  (drives spin and pulse only, never colour)
window.candyLevel = 0;        // 0..1 microphone level sent by Python
window.candyTTS = false;      // true while Candy's voice is playing
let candySpeakingTimer = null;
let candyWS = null;
let candyAwake = false;

const $ = (id) => document.getElementById(id);
const captionEl = $("caption");
const youEl = $("you");
const statusEl = $("status");
const confirmEl = $("confirm");
const confirmText = $("confirm-text");

// ---- Status line: always tells you whether you can speak -------------------
const STATUS_TEXT = {
    idle: "Say \u201cHey Candy\u201d",
    listening: "Listening",
    hearing: "Hearing you",
    understanding: "Understanding",
    thinking: "Thinking",
    speaking: "Speaking",
};
function setStatus(mode) {
    statusEl.dataset.mode = mode;
    statusEl.querySelector(".label").textContent = STATUS_TEXT[mode];
}
function restStatus() {
    setStatus(window.candyTTS ? "speaking" : (candyAwake ? "listening" : "idle"));
}
setStatus("idle");

// ---- Word-by-word text reveal ------------------------------------------------
let wordBuf = "";            // an unfinished word waiting for the rest of it
let wordQueue = [];          // finished words waiting to appear
let revealTimer = null;
let fadeTimer = null;
let fadeGen = 0;
let replyDone = true;        // Candy has finished writing this answer
let gotDeltas = false;       // this answer arrived as a stream

function addWord(word) {
    const span = document.createElement("span");
    span.className = "word";
    span.textContent = word + " ";
    captionEl.appendChild(span);
    // Keep roughly three lines: older words drop off the top
    while (captionEl.scrollHeight > captionEl.clientHeight + 2 && captionEl.firstChild !== span) {
        captionEl.removeChild(captionEl.firstChild);
    }
}

function revealStep() {
    if (!wordQueue.length) {
        clearInterval(revealTimer);
        revealTimer = null;
        scheduleFade();
        return;
    }
    const n = wordQueue.length > 14 ? 3 : wordQueue.length > 7 ? 2 : 1;   // catch up when far behind
    for (let i = 0; i < n && wordQueue.length; i++) addWord(wordQueue.shift());
}

function pushText(chunk, flush = false) {
    wordBuf += (chunk || "").replace(/[*`#]/g, "");
    const parts = wordBuf.split(/\s+/);
    wordBuf = flush ? "" : parts.pop();                 // the last piece may be half a word
    for (const w of parts) if (w) wordQueue.push(w);
    if (wordQueue.length && !revealTimer) revealTimer = setInterval(revealStep, 62);
}

// ---- Clearing the text so you know it is your turn --------------------------
function cancelFade() {
    clearTimeout(fadeTimer);
    fadeGen++;
    captionEl.classList.remove("leaving");
}

function resetCaption() {
    cancelFade();
    clearInterval(revealTimer);
    revealTimer = null;
    wordQueue = [];
    wordBuf = "";
    captionEl.replaceChildren();
    youEl.classList.remove("show");
}

function scheduleFade(delay = 2800) {
    clearTimeout(fadeTimer);
    fadeTimer = setTimeout(() => {
        if (wordQueue.length || revealTimer || window.candyTTS || !replyDone) return;   // still busy
        const gen = ++fadeGen;
        captionEl.classList.add("leaving");
        youEl.classList.remove("show");
        setTimeout(() => {
            if (gen === fadeGen) { captionEl.replaceChildren(); captionEl.classList.remove("leaving"); }
        }, 650);
    }, delay);
}

// ---- Connection to Python ------------------------------------------------------
function connectCandy() {
    const ws = new WebSocket(`ws://${location.host}/ws`);
    candyWS = ws;

    ws.onmessage = (e) => {
        let ev;
        try { ev = JSON.parse(e.data); } catch (_) { return; }

        switch (ev.type) {
            case "state":
                window.candyState = ev.value;
                if (ev.value === "thinking") {
                    setStatus("thinking");
                    replyDone = false;
                    gotDeltas = false;
                    cancelFade();
                } else {
                    candyAwake = ev.value === "listening";
                    restStatus();
                    if (replyDone) scheduleFade();
                }
                break;

            case "level":
                window.candyLevel = ev.value;
                break;

            case "hearing":                      // you started talking: clear the old answer at once
                resetCaption();
                setStatus("hearing");
                break;

            case "transcribing":                 // you stopped: Candy is working out what you said
                setStatus("understanding");
                break;

            case "user_text":
                resetCaption();
                youEl.textContent = "\u201c" + ev.text + "\u201d";
                youEl.classList.add("show");
                break;

            case "assistant_delta":
                gotDeltas = true;
                cancelFade();
                window.candyState = "speaking";
                setStatus("speaking");
                pushText(ev.content);
                clearTimeout(candySpeakingTimer);
                candySpeakingTimer = setTimeout(() => {
                    if (window.candyState === "speaking") window.candyState = "idle";
                }, 1500);
                break;

            case "reply":                        // the answer is complete
                replyDone = true;
                pushText(gotDeltas ? "" : (ev.text || ""), true);
                scheduleFade();
                break;

            case "speech":                       // Candy's voice started / stopped
                window.candyTTS = !!ev.speaking;
                if (ev.speaking) { cancelFade(); setStatus("speaking"); }
                else { restStatus(); scheduleFade(); }
                break;

            case "confirm":
                confirmText.textContent = ev.prompt || "Are you sure?";
                confirmEl.classList.add("show");
                break;
        }
    };

    ws.onclose = () => setTimeout(connectCandy, 1000);   // auto-reconnect if Python restarts
}

function candySend(obj) {                                 // UI -> Python
    if (candyWS && candyWS.readyState === WebSocket.OPEN) candyWS.send(JSON.stringify(obj));
}
window.candySend = (text) => candySend({ type: "user_message", text });

function candyConfirm(approved) {
    confirmEl.classList.remove("show");
    candySend({ type: "confirm_reply", approved });
}
$("confirm-yes").addEventListener("click", () => candyConfirm(true));
$("confirm-no").addEventListener("click", () => candyConfirm(false));
connectCandy();

// Desktop app: Python owns the microphone and sends levels over the WebSocket.
// Set to true only if you want the old browser-microphone behaviour back.
window.CANDY_BROWSER_MIC = false;

// Stand-in for the browser analyser, driven by window.candyLevel.
function makeCandyAnalyser() {
    const dataArray = new Uint8Array(256);
    const analyser = {
        getByteFrequencyData(arr) {
            const lvl = Math.min(1, window.candyLevel || 0) * 255;
            const t = performance.now() / 1000;
            for (let i = 0; i < arr.length; i++) {
                arr[i] = Math.min(255, lvl * (0.55 + 0.45 * Math.abs(Math.sin(i * 0.37 + t * 6))));
            }
        }
    };
    return { audioContext: null, analyser, dataArray };
}

// Fake "voice" amplitude (0-255 scale) while Candy speaks, because Candy's own
// voice comes from Python, not from the browser microphone.
function candySyntheticAmplitude() {
    if (window.candyState !== "speaking" && !window.candyTTS) return 0;
    const t = performance.now() / 1000;
    return 60 + 35 * Math.sin(t * 9) * Math.sin(t * 2.3);
}

// Spin faster while thinking
function candySpinBoost() {
    return window.candyState === "thinking" ? 3 : 1;
}

// ---------------------------------------------------------------------------
// Interaction tuning (new) - tweak these to change the feel
// ---------------------------------------------------------------------------
const INTERACTION = {
    rotateSensitivity: 0.005,   // radians per pixel dragged
    inertiaDecay: 2.6,          // higher = drag spin stops sooner
    maxAngularSpeed: 12,        // rad/s clamp for inertia
    mouseRadius: 1.3,           // repel radius (world units)
    mouseStrength: 18,          // repel force
    returnStiffness: 1.6,       // spring pulling particles back (lower = slower return)
    damping: 2.4,               // friction (higher = less floaty)
    explosionStrength: 6,       // click explosion power
    clickMaxTravel: 6,          // px - more than this counts as a drag, not a click
    clickMaxTime: 450           // ms - longer than this counts as a drag, not a click
};

// Initialization function
function init() {
    // Get the canvas element
    const canvas = document.getElementById('visualizer');
    // Create a new Three.js scene
    const scene = new THREE.Scene();
    // Create a new Three.js perspective camera
    const camera = new THREE.PerspectiveCamera(75, window.innerWidth / window.innerHeight, 0.1, 1000);
    // Create a new Three.js WebGL renderer with alpha transparency
    const renderer = new THREE.WebGLRenderer({ canvas: canvas, alpha: true });

    // Function to resize the canvas when the window is resized
    function resizeCanvas() {
        const width = window.innerWidth;
        const height = window.innerHeight;
        renderer.setSize(width, height);
        camera.aspect = width / height;
        camera.updateProjectionMatrix();
    }

    // Set the initial size of the renderer
    renderer.setSize(window.innerWidth, window.innerHeight);
    // Add an event listener to resize the canvas when the window is resized
    window.addEventListener('resize', resizeCanvas);

    // Set the camera position
    camera.position.z = 5;

    return { canvas, scene, camera, renderer };
}

// Particle system initialization function
function initParticleSystem(scene) {
    // Number of dots in the sphere
    const numDots = 1000;
    // Radius of the sphere
    const sphereRadius = 2;
    // Array to store the dots
    const dots = [];

    // Create a new Three.js sphere geometry
    const geometry = new THREE.SphereGeometry(sphereRadius, 32, 32);
    // Create a new Three.js points material with vertex colors, transparency, and opacity
    const material = new THREE.PointsMaterial({
        size: 0.03,
        vertexColors: true,
        transparent: true,
        opacity: 0.8
    });

    // Arrays to store the positions and colors of the dots
    const positions = [];
    const colors = [];

    // Array to store the original positions of the dots
    const originalPositions = [];

    // Precompute random offsets
    const randomOffsets = new Float32Array(numDots * 3);
    for (let i = 0; i < numDots; i++) {
        const index = i * 3;
        randomOffsets[index + 0] = (Math.random() - 0.5) * 0.1;
        randomOffsets[index + 1] = (Math.random() - 0.5) * 0.1;
        randomOffsets[index + 2] = (Math.random() - 0.5) * 0.1;
    }

    // Precompute random theta and phi values
    const randomThetaPhi = [];
    for (let i = 0; i < numDots; i++) {
        const theta = Math.random() * Math.PI;
        const phi = Math.random() * 2 * Math.PI;
        randomThetaPhi.push({ theta, phi });
    }

    // Loop to create the dots
    for (let i = 0; i < numDots; i++) {
        // Generate random theta and phi values
        const { theta, phi } = randomThetaPhi[i];

        // Calculate the x, y, and z coordinates of the dot
        const x = sphereRadius * Math.sin(theta) * Math.cos(phi);
        const y = sphereRadius * Math.sin(theta) * Math.sin(phi);
        const z = sphereRadius * Math.cos(theta);

        // Add the x, y, and z coordinates to the positions array
        positions.push(x, y, z);

        // Create a new Three.js color
        const color = new THREE.Color();
        // Calculate the hue of the color
        const hue = 0.75 + (i / numDots) * 0.25; // Hue from 0.75 (light blue) to 1.0 (light purple)
        // Set the HSL value of the color
        color.setHSL(hue, 0.7, 0.7); // Adjusted saturation and lightness
        // Add the r, g, and b values to the colors array
        colors.push(color.r, color.g, color.b);
    }

    // Store the original positions of the dots
    originalPositions.push(...positions);

    // Set the position attribute of the geometry
    geometry.setAttribute('position', new THREE.Float32BufferAttribute(positions, 3));
    // Set the color attribute of the geometry
    geometry.setAttribute('color', new THREE.Float32BufferAttribute(colors, 3));

    // Create a new Three.js points object with the geometry and material
    const particleSystem = new THREE.Points(geometry, material);
    // Add the particle system to the scene
    scene.add(particleSystem);

    return { particleSystem, geometry, material, originalPositions, randomOffsets, numDots, sphereRadius, randomThetaPhi };
}

// Audio handling function
async function initAudio() {
    if (!window.CANDY_BROWSER_MIC) return makeCandyAnalyser();
    let audioContext, analyser, dataArray;
    try {
        // Get the audio stream from the user's microphone
        const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
        // Create a new audio context
        audioContext = new AudioContext();
        // Create a new analyser
        analyser = audioContext.createAnalyser();
        // Create a new media stream source with the audio stream
        const source = audioContext.createMediaStreamSource(stream);
        // Connect the source to the analyser
        source.connect(analyser);
        // Set the FFT size of the analyser
        analyser.fftSize = 512;
        // Get the buffer length of the analyser
        const bufferLength = analyser.frequencyBinCount;
        // Create a new Uint8Array to store the frequency data
        dataArray = new Uint8Array(bufferLength);
    } catch (err) {
        // Log any errors to the console
        console.error("Error accessing microphone:", err);
        alert("We couldn't access your microphone.\n\nPlease make sure you've allowed microphone access in your browser settings.\n\nWe need this to make the visualizer work its magic!");
    }
    return { audioContext, analyser, dataArray };
}

// Particle update function
function updateParticles(particleSystem, geometry, material, originalPositions, randomOffsets, numDots, analyser, dataArray, delta) {
    let voiceDetected = false;
    let amplitudeHistory = [];
    const historyLength = 10;
    function getSmoothedAmplitude() {
        let sum = 0;
        for (let i = 0; i < dataArray.length; i++) {
            sum += dataArray[i];
        }
        const average = sum / dataArray.length;
        amplitudeHistory.push(average);
        if (amplitudeHistory.length > historyLength) amplitudeHistory.shift();
        return amplitudeHistory.reduce((a, b) => a + b, 0) / amplitudeHistory.length;
    }

    function easeOutQuad(t) {
        return t * (2 - t);
    }

    if (analyser) {
        // Get the frequency data from the analyser
        analyser.getByteFrequencyData(dataArray);

        const micAmplitude = getSmoothedAmplitude();
        const synth = candySyntheticAmplitude();            // Candy speaking
        const smoothedAmplitude = Math.max(micAmplitude, synth);

        // Dynamically adjust particle size based on amplitude
        const avgAmplitude = smoothedAmplitude / 255;
        material.size = 0.03 + avgAmplitude * 0.05; // Scale size with amplitude

        // Optionally vary opacity
        material.opacity = 0.5 + avgAmplitude * 0.3;

        // Adjust hue dynamically based on frequency bands
        const hue = 0.75 + (dataArray[0] / 255) * 0.25;     // original colour behaviour
        const color = new THREE.Color();
        color.setHSL(hue, 0.7, 0.7);
        material.color.set(color);

        const dynamicThreshold = Math.max(25, smoothedAmplitude * 0.5); // Dynamic threshold
        const resetSpeed = 2; // Adjust this value based on testing

        // Filter voice input
        if (smoothedAmplitude > dynamicThreshold) {
            voiceDetected = true;
            // Get the positions array from the geometry
            const positions = geometry.attributes.position.array;
            // Loop through the dots
            for (let i = 0; i < numDots; i++) {

                // Calculate the amplitude of the dot
                const amplitude = Math.max(dataArray[i % dataArray.length] / 255, synth / 255);
                // Calculate the index of the dot in the positions array
                const index = i * 3;
                // Update the x, y, and z coordinates of the dot
                positions[index + 0] += randomOffsets[index + 0] * amplitude;
                positions[index + 1] += randomOffsets[index + 1] * amplitude;
                positions[index + 2] += randomOffsets[index + 2] * amplitude;
            }
            // Update the position attribute of the geometry
            geometry.attributes.position.needsUpdate = true;
        } else {
            voiceDetected = false;
            // Revert to original positions
            const positions = geometry.attributes.position.array;
            for (let i = 0; i < numDots; i++) {
                const index = i * 3;
                const t = resetSpeed * delta;
                const easedT = easeOutQuad(t);
                // Smoothly transition back to the original positions
                positions[index + 0] += (originalPositions[index + 0] - positions[index + 0]) * easedT;
                positions[index + 1] += (originalPositions[index + 1] - positions[index + 1]) * easedT;
                positions[index + 2] += (originalPositions[index + 2] - positions[index + 2]) * easedT;
            }
            // Update the position attribute of the geometry
            geometry.attributes.position.needsUpdate = true;
        }
    }
}

// Rendering function
// autoFactor (new, default 1) smoothly fades the idle spin while the user drags
function render(renderer, scene, camera, particleSystem, autoFactor = 1) {
    // Rotate the particle system
    const spin = candySpinBoost();
    particleSystem.rotation.x += 0.005 * autoFactor * spin;
    particleSystem.rotation.y += 0.01 * autoFactor * spin;

    // Render the scene
    renderer.render(scene, camera);
}

// Reset dot positions function
function resetDotPositions(geometry, sphereRadius, numDots, randomThetaPhi, originalPositions) {
    // Loop through the dots
    const positions = geometry.attributes.position.array;
    for (let i = 0; i < numDots; i++) {
        // Generate random theta and phi values
        const { theta, phi } = randomThetaPhi[i];

        // Calculate the x, y, and z coordinates of the dot
        const x = sphereRadius * Math.sin(theta) * Math.cos(phi);
        const y = sphereRadius * Math.sin(theta) * Math.sin(phi);
        const z = sphereRadius * Math.cos(theta);

        const index = i * 3;
        // Reset the x, y, and z coordinates of the dot with a small offset from the original position
        positions[index + 0] = x + originalPositions[index + 0] * 0.1;
        positions[index + 1] = y + originalPositions[index + 1] * 0.1;
        positions[index + 2] = z + originalPositions[index + 2] * 0.1;
    }
    geometry.attributes.position.needsUpdate = true;
}

// ---------------------------------------------------------------------------
// NEW: pointer interaction (drag-rotate, mouse repel, click explosion, spring return)
//
// How it stays compatible with the existing voice/fluid motion:
// every particle carries a separate "offset" + "velocity" layer. Each frame the
// offsets are removed from the position buffer, the original updateParticles()
// runs on the clean positions exactly as before, then the offsets are
// re-applied on top. So the voice animation is never touched.
// ---------------------------------------------------------------------------
function initInteraction(canvas, camera, particleSystem, geometry, numDots, sphereRadius, randomThetaPhi, originalPositions) {
    const cfg = INTERACTION;
    const positions = geometry.attributes.position.array;
    const offsets = new Float32Array(numDots * 3);
    const velocities = new Float32Array(numDots * 3);

    // Reusable math objects (no per-frame allocations)
    const raycaster = new THREE.Raycaster();
    const inverse = new THREE.Matrix4();
    const rayOrigin = new THREE.Vector3();
    const rayDir = new THREE.Vector3();
    const AXIS_X = new THREE.Vector3(1, 0, 0);
    const AXIS_Y = new THREE.Vector3(0, 1, 0);
    const qx = new THREE.Quaternion();
    const qy = new THREE.Quaternion();
    const qd = new THREE.Quaternion();

    const state = {
        dragging: false,
        startX: 0, startY: 0, startTime: 0,
        lastX: 0, lastY: 0,
        dragDX: 0, dragDY: 0,
        angVelX: 0, angVelY: 0,
        autoFactor: 1,
        hasPointer: false,
        influence: 0,
        target: new THREE.Vector2(0, 0),
        smooth: new THREE.Vector2(0, 0),
        pendingExplosion: null
    };

    canvas.style.touchAction = 'none';     // let touch drag rotate instead of scrolling
    canvas.style.cursor = 'grab';

    const toNDC = (e, out) => out.set((e.clientX / window.innerWidth) * 2 - 1, -(e.clientY / window.innerHeight) * 2 + 1);

    canvas.addEventListener('pointerdown', (e) => {
        if (e.pointerType === 'mouse' && e.button !== 0) return;
        state.dragging = true;
        state.startX = state.lastX = e.clientX;
        state.startY = state.lastY = e.clientY;
        state.startTime = performance.now();
        state.dragDX = state.dragDY = 0;
        toNDC(e, state.target);
        if (e.pointerType === 'mouse') {
            state.hasPointer = true;
        }
        try { canvas.setPointerCapture(e.pointerId); } catch (_) { /* ignore */ }
        canvas.style.cursor = 'grabbing';
    });

    canvas.addEventListener('pointermove', (e) => {
        toNDC(e, state.target);
        if (e.pointerType === 'mouse') {
            if (!state.hasPointer) state.smooth.copy(state.target); // avoid a sweep from the old position
            state.hasPointer = true;
        }
        if (state.dragging) {
            state.dragDX += e.clientX - state.lastX;
            state.dragDY += e.clientY - state.lastY;
            state.lastX = e.clientX;
            state.lastY = e.clientY;
        }
    });

    function endPointer(e, cancelled) {
        if (!state.dragging) return;
        state.dragging = false;
        canvas.style.cursor = 'grab';
        try { canvas.releasePointerCapture(e.pointerId); } catch (_) { /* ignore */ }

        const travel = Math.hypot(e.clientX - state.startX, e.clientY - state.startY);
        const elapsed = performance.now() - state.startTime;
        if (!cancelled && travel < cfg.clickMaxTravel && elapsed < cfg.clickMaxTime) {
            state.pendingExplosion = toNDC(e, new THREE.Vector2());
        }
        if (e.pointerType !== 'mouse') state.hasPointer = false;
    }
    canvas.addEventListener('pointerup', (e) => endPointer(e, false));
    canvas.addEventListener('pointercancel', (e) => endPointer(e, true));
    canvas.addEventListener('pointerleave', (e) => {
        if (!state.dragging) state.hasPointer = false;
    });

    // Convert an NDC pointer position into a ray in the sphere's local space
    function setLocalRay(ndc) {
        raycaster.setFromCamera(ndc, camera);
        rayOrigin.copy(raycaster.ray.origin).applyMatrix4(inverse);
        rayDir.copy(raycaster.ray.direction).transformDirection(inverse);
    }

    function applyRotation(rx, ry) {
        if (rx === 0 && ry === 0) return;
        qx.setFromAxisAngle(AXIS_X, rx);
        qy.setFromAxisAngle(AXIS_Y, ry);
        qd.multiplyQuaternions(qx, qy);
        particleSystem.quaternion.premultiply(qd).normalize();
    }

    function explode(ndc) {
        // Reuse the original burst reset, then launch every particle outward
        resetDotPositions(geometry, sphereRadius, numDots, randomThetaPhi, originalPositions);
        setLocalRay(ndc);
        const ox = rayOrigin.x, oy = rayOrigin.y, oz = rayOrigin.z;
        const dx = rayDir.x, dy = rayDir.y, dz = rayDir.z;

        for (let i = 0; i < numDots; i++) {
            const idx = i * 3;
            const px = originalPositions[idx], py = originalPositions[idx + 1], pz = originalPositions[idx + 2];
            const len = Math.hypot(px, py, pz) || 1;
            const nx = px / len, ny = py / len, nz = pz / len;

            // Particles nearest the click get an extra shockwave kick
            const wx = px - ox, wy = py - oy, wz = pz - oz;
            const t = wx * dx + wy * dy + wz * dz;
            const ex = wx - t * dx, ey = wy - t * dy, ez = wz - t * dz;
            const d2 = ex * ex + ey * ey + ez * ez;
            const shock = 1 + 0.8 * Math.exp(-d2 / (2 * 0.9 * 0.9));

            const s = cfg.explosionStrength * (0.55 + Math.random() * 0.9) * shock;
            velocities[idx + 0] += nx * s + (Math.random() - 0.5) * 0.35 * s;
            velocities[idx + 1] += ny * s + (Math.random() - 0.5) * 0.35 * s;
            velocities[idx + 2] += nz * s + (Math.random() - 0.5) * 0.35 * s;
        }
    }

    return {
        // Call BEFORE updateParticles: strips our offset layer from the buffer
        removeOffsets() {
            for (let j = 0; j < offsets.length; j++) positions[j] -= offsets[j];
        },

        // Call AFTER updateParticles: runs rotation + physics, re-applies offsets.
        // Returns the idle auto-rotation factor for render().
        step(dt) {
            // ---- drag rotation with inertia ----
            if (state.dragging) {
                const rx = state.dragDY * cfg.rotateSensitivity;
                const ry = state.dragDX * cfg.rotateSensitivity;
                state.dragDX = state.dragDY = 0;
                applyRotation(rx, ry);
                const k = 1 - Math.exp(-22 * dt);
                state.angVelX += (rx / dt - state.angVelX) * k;
                state.angVelY += (ry / dt - state.angVelY) * k;
                state.autoFactor += (0 - state.autoFactor) * (1 - Math.exp(-10 * dt));
            } else {
                applyRotation(state.angVelX * dt, state.angVelY * dt);
                const decay = Math.exp(-cfg.inertiaDecay * dt);
                state.angVelX *= decay;
                state.angVelY *= decay;
                if (Math.abs(state.angVelX) < 1e-4) state.angVelX = 0;
                if (Math.abs(state.angVelY) < 1e-4) state.angVelY = 0;
                state.autoFactor += (1 - state.autoFactor) * (1 - Math.exp(-1.2 * dt));
            }
            const maxV = cfg.maxAngularSpeed;
            state.angVelX = Math.max(-maxV, Math.min(maxV, state.angVelX));
            state.angVelY = Math.max(-maxV, Math.min(maxV, state.angVelY));

            // Matrices for local-space ray math
            camera.updateMatrixWorld();
            particleSystem.updateMatrixWorld(true);
            inverse.copy(particleSystem.matrixWorld).invert();

            // ---- click explosion ----
            if (state.pendingExplosion) {
                explode(state.pendingExplosion);
                state.pendingExplosion = null;
            }

            // ---- smooth mouse tracking + fade of repel influence ----
            state.smooth.x += (state.target.x - state.smooth.x) * (1 - Math.exp(-18 * dt));
            state.smooth.y += (state.target.y - state.smooth.y) * (1 - Math.exp(-18 * dt));
            const wantInfluence = (state.hasPointer && !state.dragging) ? 1 : 0;
            state.influence += (wantInfluence - state.influence) * (1 - Math.exp(-8 * dt));

            // ---- mouse repel ----
            if (state.influence > 0.01) {
                setLocalRay(state.smooth);
                const ox = rayOrigin.x, oy = rayOrigin.y, oz = rayOrigin.z;
                const dx = rayDir.x, dy = rayDir.y, dz = rayDir.z;
                const R = cfg.mouseRadius, R2 = R * R;
                const strength = cfg.mouseStrength * state.influence * dt;

                for (let i = 0; i < numDots; i++) {
                    const idx = i * 3;
                    const px = positions[idx] + offsets[idx];
                    const py = positions[idx + 1] + offsets[idx + 1];
                    const pz = positions[idx + 2] + offsets[idx + 2];

                    const wx = px - ox, wy = py - oy, wz = pz - oz;
                    const t = wx * dx + wy * dy + wz * dz;
                    const ex = wx - t * dx, ey = wy - t * dy, ez = wz - t * dz;
                    const d2 = ex * ex + ey * ey + ez * ez;

                    if (d2 < R2) {
                        const d = Math.sqrt(d2);
                        const f = 1 - d / R;
                        const a = strength * f * f;
                        if (d > 1e-4) {
                            velocities[idx + 0] += (ex / d) * a;
                            velocities[idx + 1] += (ey / d) * a;
                            velocities[idx + 2] += (ez / d) * a;
                        } else {
                            velocities[idx + 0] += (Math.random() - 0.5) * a;
                            velocities[idx + 1] += (Math.random() - 0.5) * a;
                            velocities[idx + 2] += (Math.random() - 0.5) * a;
                        }
                    }
                }
            }

            // ---- spring return + damping (this is the slow, smooth settle) ----
            const damp = Math.exp(-cfg.damping * dt);
            const k = cfg.returnStiffness * dt;
            for (let j = 0; j < offsets.length; j++) {
                let o = offsets[j];
                let v = velocities[j];
                v -= o * k;
                v *= damp;
                o += v * dt;
                if (Math.abs(o) < 1e-5 && Math.abs(v) < 1e-4) { o = 0; v = 0; }
                offsets[j] = o;
                velocities[j] = v;
            }

            // ---- re-apply offsets on top of the voice-driven positions ----
            for (let j = 0; j < offsets.length; j++) positions[j] += offsets[j];
            geometry.attributes.position.needsUpdate = true;

            return state.autoFactor;
        }
    };
}

// Main animation loop
async function animate() {
    const { canvas, scene, camera, renderer } = init();
    const { particleSystem, geometry, material, originalPositions, randomOffsets, numDots, sphereRadius, randomThetaPhi } = initParticleSystem(scene);
    const { audioContext, analyser, dataArray } = await initAudio();

    // New: drag / repel / explosion / spring-return layer
    const interaction = initInteraction(canvas, camera, particleSystem, geometry, numDots, sphereRadius, randomThetaPhi, originalPositions);

    let lastUpdate = performance.now();
    let lastFrame = performance.now();

    document.addEventListener('click', async () => {
        if (audioContext && audioContext.state === 'suspended') {
            await audioContext.resume();
        }
    });

    // Animation loop
    function animationLoop() {
        requestAnimationFrame(animationLoop);

        const now = performance.now();
        const delta = (now - lastUpdate) / 1000; // Delta time in seconds
        const frameDt = Math.min((now - lastFrame) / 1000, 0.05); // clamped per-frame dt for physics
        lastFrame = now;

        // Strip interaction offsets so the original voice animation works on clean positions
        interaction.removeOffsets();

        if (delta > 0.016) { // Update approximately every 60 FPS
            if (analyser && dataArray) {
                updateParticles(particleSystem, geometry, material, originalPositions, randomOffsets, numDots, analyser, dataArray, delta);
            }
            lastUpdate = now;
        }

        // Re-apply offsets, handle drag rotation, repel, explosion and spring return
        const autoFactor = interaction.step(Math.max(frameDt, 0.001));

        render(renderer, scene, camera, particleSystem, autoFactor);
    }

    animationLoop();
}

// Start the animation
animate();