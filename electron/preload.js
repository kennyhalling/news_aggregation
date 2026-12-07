const { contextBridge, ipcRenderer } = require("electron");

function arg(name) {
    const found = process.argv.find((a) => a.startsWith(`--${name}=`));
    return found ? found.slice(name.length + 3) : null;
}

contextBridge.exposeInMainWorld("newsApp", {
    apiBase: arg("api-base"),      // null on the login screen: no backend yet
    apiToken: arg("api-token"),
    user: arg("user"),             // the signed-in email, or null
    accounts: {
        create: (email, password) => ipcRenderer.invoke("accounts:create", email, password),
        login: (email, password) => ipcRenderer.invoke("accounts:login", email, password),
        logout: () => ipcRenderer.invoke("accounts:logout"),
    },
});