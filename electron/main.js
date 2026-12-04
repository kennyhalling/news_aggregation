const { app, BrowserWindow, dialog, shell } = require("electron");
const { spawn } = require("child_process");
const crypto = require("crypto");
const net = require("net");
const path = require("path");
const fs = require("fs");
const gotLock = app.requestSingleInstanceLock();

function log(line) {
        const text = `${new Date().toISOString()} ${line}`;
        console.log(text);
        try {
        fs.mkdirSync(app.getPath("userData"), { recursive: true });
        fs.appendFileSync(path.join(app.getPath("userData"), "app.log"), text + "\n");
    } catch {
        /* logging must never crash the app */
    }
}
let backendError = null;
let backend = null;
let mainWindow = null;

//Ask the OS for an unused port, then release it so the backend can use it
function getFreePort() {
    return new Promise((resolve, reject) => {
        const server = net.createServer();
        server.on("error", reject);
        server.listen(0, "127.0.0.1", () =>{
            const { port } = server.address();
            server.close(() => resolve(port))
        });
    });
}

function startBackend(port, token){
    const env = { ...process.env, NEWS_APP_PORT: String(port), NEWS_APP_TOKEN: token, NEWS_APP_VERSION: app.getVersion()};
    if (app.isPackaged) {
        env.NEWS_APP_DATA_DIR = path.join(app.getPath("userData"), "data");
        const exe = path.join(process.resourcesPath, "backend", "backend.exe");
        backend = spawn(exe, [], {env, windowsHide: true});
    } else {
        const cwd = path.join(__dirname, "..", "backend");
        backend = spawn("python", ["run_backend.py"], { cwd, env, windowsHide: true});
    }
    backend.stdout.on("data", (d) => log(`[backend] ${String(d).trimEnd()}`));
    backend.stderr.on("data", (d) => log(`[backend] ${String(d).trimEnd()}`));
    backend.on("exit", (code) => log(`[backend] exited with code ${code}`));
    backend.on("error", (err) => { backendError = err; log(`[backend] failed to start: ${err.message}`); });
}

function stopBackend() {
    if (backend && backend.exitCode === null){
        spawn("taskkill", ["/pid", String(backend.pid), "/T", "/F"]);
    }
}

async function waitForBackend(baseUrl, timeoutMs = 60000) {
    const start = Date.now()
    while (Date.now() -  start < timeoutMs){
        if (backendError) throw new Error(`The backend could not start: ${backendError.message}`);
        if (backend.exitCode !== null) throw new Error(`The backend stopped unexpectedly (code ${backend.exitCode}).`);
        try {
            const res = await fetch(`${baseUrl}/health`);
            if (res.ok) return;
        } catch {
            /* not up yet */
        }
        await new Promise((r) => setTimeout(r, 300));
    }
    throw new Error("The backend did not start within 30 seconds.");
}

function createWindow(baseUrl, token){
    mainWindow = new BrowserWindow({
        width: 1100,
        height: 800,
        webPreferences: {
            preload: path.join(__dirname, "preload.js"),
            contextIsolation: true,
            nodeIntegration: false,
            additionalArguments: [`--api-base=${baseUrl}`, `--api-token=${token}`],
        },
        autoHideMenuBar: true
    });

    mainWindow.webContents.setWindowOpenHandler(({ url}) => {
        if (url.startsWith("http://") || url.startsWith("https://")) shell.openExternal(url);
        return { action: "deny" };
    });

    if (app.isPackaged) {
        mainWindow.loadFile(path.join(process.resourcesPath, "ui", "index.html"));
    } else {
        mainWindow.loadURL("http://localhost:5173");
    }
}

if (!gotLock){
    app.quit();
} else {
    app.on("second-instance", () => {
        if (mainWindow){
            if (mainWindow.isMinimized()) mainWindow.restore();
            mainWindow.focus();
        }
    });

    app.whenReady().then(async () => {
        try {
            const port = await getFreePort();
            const token = crypto.randomBytes(32).toString("hex");
            const baseUrl = `http://127.0.0.1:${port}`;
            startBackend(port, token);
            await waitForBackend(baseUrl);
            createWindow(baseUrl, token);
        } catch (err) {
            dialog.showErrorBox(
                "News Aggregator couldn't start",
                `${err.message}\n\nDetails are in:\n${path.join(app.getPath("userData"), "app.log")}`
            );
            app.quit();
        }
    });
}

app.on("window-all-closed", () => app.quit());
app.on("will-quit", stopBackend);