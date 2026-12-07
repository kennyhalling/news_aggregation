// Local accounts for the desktop app. Each account is an email and a salted scrypt hash in
// accounts.json, plus its own data folder under profiles/<id>/.
//
// This keeps one person's saved articles and settings apart from another's on a shared
// computer. It is not protection against someone who can read the files on disk: the data
// folders are not encrypted. There is no password reset, because nothing here can verify an email.
const crypto = require("crypto");
const fs = require("fs");
const path = require("path");

const EMAIL = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

function makeAccounts(rootDir) {
    const file = path.join(rootDir, "accounts.json");

    function readAll() {
        try {
        const list = JSON.parse(fs.readFileSync(file, "utf8"));
        return Array.isArray(list) ? list : [];
        } catch {
        return [];                                  // no file yet, or unreadable: no accounts
        }
    }

    function writeAll(list) {
        fs.mkdirSync(rootDir, { recursive: true });
        const tmp = file + ".tmp";
        fs.writeFileSync(tmp, JSON.stringify(list, null, 2));
        fs.renameSync(tmp, file);                     // a crash mid-write can't leave half a file
    }

    const normalize = (email) => String(email || "").trim().toLowerCase();
    const hashPassword = (password, salt) => crypto.scryptSync(password, salt, 64);
    const profileDir = (id) => path.join(rootDir, "profiles", id);

    function create(email, password) {
        email = normalize(email);
        if (!EMAIL.test(email)) throw new Error("Enter a valid email address.");
        if (typeof password !== "string" || password.length < 8) {
        throw new Error("The password must be at least 8 characters.");
        }
        const list = readAll();
        if (list.some((a) => a.email === email)) throw new Error("There is already an account with that email.");

        const salt = crypto.randomBytes(16);
        const account = {
            id: crypto.randomUUID(),
            email,
            salt: salt.toString("hex"),
            hash: hashPassword(password, salt).toString("hex"),
            created: new Date().toISOString(),
        };
        writeAll([...list, account]);
        fs.mkdirSync(profileDir(account.id), { recursive: true });
        return { id: account.id, email, dataDir: profileDir(account.id) };
    }

    function verify(email, password) {
        const account = readAll().find((a) => a.email === normalize(email));
        if (!account || typeof password !== "string") return null;
        const expected = Buffer.from(account.hash, "hex");
        const actual = hashPassword(password, Buffer.from(account.salt, "hex"));
        if (!crypto.timingSafeEqual(expected, actual)) return null;
        fs.mkdirSync(profileDir(account.id), { recursive: true });
        return { id: account.id, email: account.email, dataDir: profileDir(account.id) };
    }

    return { create, verify, profileDir, count: () => readAll().length };
}

module.exports = { makeAccounts };