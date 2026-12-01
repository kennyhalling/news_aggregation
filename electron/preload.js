const { contextBridge } = require("electron");

function arg(name) {
    const found = process.argv.find((a) => a.startsWith(`--${name}=`));
    return found ? found.slice(name.length + 3) : null;
}

contextBridge.exposeInMainWorld("newsApp", {
    apiBase: arg("api-base"),
    apiToken: arg("api-token"),
});