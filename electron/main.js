const { app, BrowserWindow, dialog, ipcMain, shell } = require("electron");
const { spawn } = require("child_process");
const crypto = require("crypto");
const net = require("net");
const path = require("path");
const fs = require("fs");
const { makeAccounts } = require("./accounts");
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
let switching = false;     // true while a login or logout is in progress
const accounts = makeAccounts(app.getPath("userData"));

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

// Each account's backend runs with that account's own data folder and key slot.
function startBackend(port, token, user){
    backendError = null;
    const env = { ...process.env, NEWS_APP_PORT: String(port), NEWS_APP_TOKEN: token,
                NEWS_APP_VERSION: app.getVersion(),
                NEWS_APP_DATA_DIR: user.dataDir, NEWS_APP_PROFILE: user.id };
    if (app.isPackaged) {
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

// Resolves once the backend has really exited, so a new one never shares its database file.
function stopBackend() {
    return new Promise((resolve) => {
        if (!backend || backend.exitCode !== null) return resolve();
        backend.once("exit", () => resolve());
        spawn("taskkill", ["/pid", String(backend.pid), "/T", "/F"]);
        setTimeout(resolve, 5000);      // never wait forever
    });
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
    throw new Error("The backend did not start within 60 seconds.");
}

// baseUrl, token and user are null on the login screen: no backend is running yet.
function createWindow(baseUrl, token, user){
    const args = [];
    if (baseUrl) args.push(`--api-base=${baseUrl}`, `--api-token=${token}`);
    if (user) args.push(`--user=${user.email}`);
    mainWindow = new BrowserWindow({
        width: 1100,
        height: 800,
        webPreferences: {
            preload: path.join(__dirname, "preload.js"),
            contextIsolation: true,
            nodeIntegration: false,
            additionalArguments: args,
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

// A window's arguments are fixed when it is created, so logging in or out opens a new window
// and then closes the old one. The new one exists first, so the app doesn't think it is finished.
function showWindow(baseUrl, token, user) {
    const old = mainWindow;
    createWindow(baseUrl, token, user);
    if (old && !old.isDestroyed()) old.destroy();
}

async function openSession(user) {
    await stopBackend();
    const port = await getFreePort();
    const token = crypto.randomBytes(32).toString("hex");
    const baseUrl = `http://127.0.0.1:${port}`;
    startBackend(port, token, user);
    try {
        await waitForBackend(baseUrl);
    } catch (err) {
        await stopBackend();
        throw err;
    }
    showWindow(baseUrl, token, user);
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

    // What the login screen can ask for. Each answers {ok: true} or {ok: false, error}.
    async function guarded(work) {
        if (switching) return { ok: false, error: "Please wait a moment." };
        switching = true;
        try {
            await work();
            return { ok: true };
        } catch (err) {
            log(`[accounts] ${err.message}`);
            return { ok: false, error: err.message };
        } finally {
            switching = false;
        }
    }

    ipcMain.handle("accounts:create", (_event, email, password) => guarded(async () => {
        const firstAccount = accounts.count() === 0;
        const user = accounts.create(email, password);
        if (firstAccount) adoptOldData(user);
        await openSession(user);
    }));

    ipcMain.handle("accounts:login", (_event, email, password) => guarded(async () => {
        const user = accounts.verify(email, password);
        if (!user) throw new Error("Wrong email or password.");
        await openSession(user);
    }));

    ipcMain.handle("accounts:logout", () => guarded(async () => {
        await stopBackend();
        showWindow(null, null, null);
    }));

    // Versions before accounts kept everything in <app data>/data. The first account created
    // takes that over, so an upgrade doesn't make someone's saved articles seem to vanish.
    function adoptOldData(user) {
        const old = path.join(app.getPath("userData"), "data");
        try {
            if (fs.existsSync(path.join(old, "news.db"))) {
                fs.cpSync(old, user.dataDir, { recursive: true });
                log(`[accounts] copied earlier data into the first account`);
            }
        } catch (err) {
            log(`[accounts] could not copy earlier data: ${err.message}`);
        }
    }

    app.whenReady().then(() => createWindow(null, null, null));
}

app.on("window-all-closed", () => app.quit());
app.on("will-quit", () => { stopBackend(); });