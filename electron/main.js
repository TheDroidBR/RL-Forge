/**
 * RL Forge — Electron Main Process
 * Spawns Python Flask backend, reads the port, opens BrowserWindow.
 */

const { app, BrowserWindow, ipcMain, dialog, shell } = require("electron");
const { spawn } = require("child_process");
const path = require("path");
const fs   = require("fs");

let mainWindow = null;
let pyProcess  = null;
let apiPort    = null;

function log(msg) {
  try {
    const logDir = path.join(process.env.APPDATA || "", "RLForge");
    if (!fs.existsSync(logDir)) fs.mkdirSync(logDir, { recursive: true });
    fs.appendFileSync(path.join(logDir, "startup.log"), `[${new Date().toISOString()}] ${msg}\n`);
  } catch {}
}

// ── Find Python executable ────────────────────────────────────────────────────
function findPython() {
  log(`[FindPython] resourcesPath: ${process.resourcesPath}`);
  // In packaged app, look for bundled executable
  const candidates = [
    path.join(process.resourcesPath || "", "python", "rl_forge_api.exe"),
    path.join(process.resourcesPath || "", "python", "rl_forge_api"),
  ];
  for (const c of candidates) {
    log(`[FindPython] checking candidate: ${c} (exists: ${fs.existsSync(c)})`);
    if (fs.existsSync(c)) return { exe: c, args: [] };
  }
  // Development: run api/server.py directly
  const serverScript = path.join(__dirname, "..", "api", "server.py");

  // 1. Try local workspace virtual environment (.venv)
  const venvCandidates = [
    path.resolve(__dirname, "..", ".venv", "Scripts", "python.exe"),
    path.resolve(__dirname, "..", "..", ".venv", "Scripts", "python.exe"),
    path.resolve(__dirname, "..", "..", "..", ".venv", "Scripts", "python.exe"),
    "D:\\Itens\\Antigravity\\.venv\\Scripts\\python.exe",
  ];
  for (const venvPython of venvCandidates) {
    const venvDir = path.dirname(path.dirname(venvPython));
    const venvCfg = path.join(venvDir, "pyvenv.cfg");
    if (fs.existsSync(venvPython) && fs.existsSync(venvCfg)) {
      log(`[FindPython] using venv Python: ${venvPython}`);
      return { exe: venvPython, args: [serverScript] };
    }
  }

  // 2. Try common specific Windows installations
  const localAppData = process.env.LOCALAPPDATA || path.join(process.env.USERPROFILE, "AppData", "Local");
  const commonPaths = [
    path.join(localAppData, "Programs", "Python", "Python314", "python.exe"),
    path.join(localAppData, "Programs", "Python", "Python312", "python.exe"),
  ];
  for (const p of commonPaths) {
    if (fs.existsSync(p)) return { exe: p, args: [serverScript] };
  }

  // 3. Fallback to py Windows launcher
  return { exe: "py", args: [serverScript] };
}

// ── Spawn Python backend ──────────────────────────────────────────────────────
function startPython() {
  return new Promise((resolve, reject) => {
    const { exe, args } = findPython();
    const cwd = process.resourcesPath && fs.existsSync(process.resourcesPath)
      ? process.resourcesPath
      : path.join(__dirname, "..");

    log(`[StartPython] Spawning: ${exe} in cwd: ${cwd}`);

    let timer = null;
    let resolved = false;

    pyProcess = spawn(exe, args, {
      cwd,
      stdio: ["ignore", "pipe", "pipe"],
      windowsHide: true,
    });

    log(`[StartPython] Child process PID: ${pyProcess.pid}`);

    let buffer = "";

    pyProcess.stdout.on("data", (data) => {
      const text = data.toString();
      buffer += text;
      log(`[Python stdout] ${text.trim()}`);
      const match = buffer.match(/PORT:(\d+)/);
      if (match && !resolved) {
        resolved = true;
        if (timer) { clearTimeout(timer); timer = null; }
        apiPort = parseInt(match[1], 10);
        log(`[Electron] Python API on port ${apiPort}`);
        resolve(apiPort);
      }
    });

    pyProcess.stderr.on("data", (d) => {
      const msg = d.toString();
      log(`[Python stderr] ${msg.trim()}`);
    });

    pyProcess.on("error", (err) => {
      log(`[Python spawn error] ${err.message}`);
      if (timer) { clearTimeout(timer); timer = null; }
      if (!resolved) { resolved = true; reject(err); }
    });

    pyProcess.on("exit", (code, signal) => {
      log(`[Python exit] code: ${code}, signal: ${signal}`);
    });

    // Timeout safety (35s)
    timer = setTimeout(() => {
      if (!resolved) {
        resolved = true;
        log("[Electron] Python startup timeout reached (35s)");
        reject(new Error("Python startup timeout"));
      }
    }, 35000);
  });
}

// ── Create Window ─────────────────────────────────────────────────────────────
function createWindow(port) {
  log(`[CreateWindow] Initializing BrowserWindow for port ${port}`);
  mainWindow = new BrowserWindow({
    width:  1280,
    height: 780,
    minWidth:  960,
    minHeight: 620,
    frame: false,
    titleBarStyle: "hidden",
    backgroundColor: "#0f1117",
    icon: path.join(__dirname, "..", "assets", "icon.ico"),
    show: false,   // show only after ready-to-show to avoid white flash
    webPreferences: {
      preload:          path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration:  false,
    },
  });

  // Fallback: force show window after 3 seconds so the app never disappears silently
  setTimeout(() => {
    if (mainWindow && !mainWindow.isDestroyed() && !mainWindow.isVisible()) {
      log("[CreateWindow] Fallback timer triggered - forcing mainWindow.show()");
      mainWindow.show();
    }
  }, 3000);

  // Retry loading Flask with more attempts and log progress
  const tryLoad = (attempt = 0) => {
    if (!mainWindow || mainWindow.isDestroyed()) return;
    const url = `http://127.0.0.1:${port}`;
    log(`[LoadURL] Attempt ${attempt} -> ${url}`);
    mainWindow.loadURL(url).then(() => {
      log(`[LoadURL] Successfully loaded ${url}`);
    }).catch((err) => {
      log(`[LoadURL] Attempt ${attempt} failed: ${err.message}`);
      if (attempt < 25) {
        setTimeout(() => tryLoad(attempt + 1), 400);
      } else {
        log("[LoadURL] Failed to load after 25 attempts.");
        if (mainWindow && !mainWindow.isDestroyed()) {
          mainWindow.show();
        }
      }
    });
  };
  tryLoad();

  mainWindow.once("ready-to-show", () => {
    log("[MainWindow] ready-to-show event fired. Calling show().");
    mainWindow.show();
  });
  mainWindow.on("closed", () => {
    log("[MainWindow] closed event fired.");
    mainWindow = null;
  });
}

// ── IPC Handlers ─────────────────────────────────────────────────────────────
ipcMain.handle("dialog:openFolder", async () => {
  const result = await dialog.showOpenDialog(mainWindow, {
    properties: ["openDirectory"],
    title: "Selecione a pasta CookedPCConsole do Rocket League",
  });
  return result.canceled ? null : result.filePaths[0];
});

ipcMain.handle("dialog:openFile", async () => {
  const result = await dialog.showOpenDialog(mainWindow, {
    properties: ["openFile"],
    filters: [{ name: "Pacote Unreal (.upk)", extensions: ["upk"] }],
    title: "Selecione um arquivo UPK para validar",
  });
  return result.canceled ? null : result.filePaths[0];
});

ipcMain.handle("dialog:openImage", async (_e, title) => {
  const result = await dialog.showOpenDialog(mainWindow, {
    properties: ["openFile"],
    filters: [{ name: "Imagens", extensions: ["png", "jpg", "jpeg", "webp", "bmp"] }],
    title: title || "Selecione uma imagem",
  });
  return result.canceled ? null : result.filePaths[0];
});

ipcMain.handle("dialog:saveImage", async (_e, defaultName) => {
  const result = await dialog.showSaveDialog(mainWindow, {
    defaultPath: defaultName || "uv_template.png",
    filters: [{ name: "Imagem PNG", extensions: ["png"] }],
    title: "Salvar Template UV",
  });
  return result.canceled ? null : result.filePath;
});

ipcMain.handle("dialog:openDecalPack", async () => {
  const result = await dialog.showOpenDialog(mainWindow, {
    properties: ["openFile"],
    filters: [{ name: "Decal Pack / Imagem", extensions: ["zip", "png", "jpg", "jpeg", "webp", "bmp"] }],
    title: "Importar Decal ou Pack AlphaConsole (.zip / .png)",
  });
  return result.canceled ? null : result.filePaths[0];
});

ipcMain.handle("dialog:openDecalFolder", async () => {
  const result = await dialog.showOpenDialog(mainWindow, {
    properties: ["openDirectory"],
    title: "Selecionar pasta de Decal AlphaConsole",
  });
  return result.canceled ? null : result.filePaths[0];
});

ipcMain.handle("window:minimize",  () => mainWindow?.minimize());
ipcMain.handle("window:maximize",  () => {
  if (mainWindow?.isMaximized()) mainWindow.unmaximize();
  else mainWindow?.maximize();
});
ipcMain.handle("window:close",     () => mainWindow?.close());
ipcMain.handle("window:isMaximized", () => mainWindow?.isMaximized() ?? false);

ipcMain.handle("shell:openExternal", (_e, url) => shell.openExternal(url));

// ── App Lifecycle ─────────────────────────────────────────────────────────────
app.whenReady().then(async () => {
  log("[App] whenReady fired.");
  if (process.platform === "win32") {
    app.setAppUserModelId("com.thedroid.rlforge");
  }
  try {
    const port = await startPython();
    createWindow(port);
  } catch (err) {
    log(`[App] Failed to start Python backend: ${err.message}`);
    createWindow(3000);
  }
});

app.on("window-all-closed", () => {
  log("[App] window-all-closed fired.");
  if (pyProcess) pyProcess.kill();
  if (process.platform !== "darwin") app.quit();
});

app.on("before-quit", () => {
  log("[App] before-quit fired.");
  if (pyProcess) pyProcess.kill();
});
