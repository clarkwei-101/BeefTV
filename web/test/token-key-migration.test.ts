import { afterEach, beforeEach, expect, test } from "bun:test";

// Regression: the BeefTV -> clarkweiTV rename moved the localStorage keys that
// hold the session token and the deployment access token. An upgraded browser
// still has the token under the OLD key and nothing under the new one, so
// readAccessToken() returned null and every write came back 401.
//
// The fix reads the legacy key and migrates it across. This test locks that
// behaviour down: the old key must stay readable, the value must survive the
// migration, and logging out must clear the legacy key too.

const LEGACY_ACCESS_KEY = "beeftv.access.token";
const LEGACY_AUTH_KEY = "beeftv.auth.token";

function makeStorage(): Storage {
    const map = new Map<string, string>();
    return {
        get length() {
            return map.size;
        },
        clear: () => map.clear(),
        getItem: (key: string) => map.get(key) ?? null,
        key: (index: number) => Array.from(map.keys())[index] ?? null,
        removeItem: (key: string) => void map.delete(key),
        setItem: (key: string, value: string) => void map.set(key, value),
    } as Storage;
}

let restoreLocalStorage: (() => void) | null = null;

beforeEach(() => {
    const original = Object.getOwnPropertyDescriptor(globalThis, "localStorage");
    restoreLocalStorage = original
        ? () => {
              Object.defineProperty(globalThis, "localStorage", original);
          }
        : () => {
              delete (globalThis as Record<string, unknown>).localStorage;
          };
});

afterEach(() => {
    restoreLocalStorage?.();
    restoreLocalStorage = null;
});

function installStorage(store: Storage) {
    Object.defineProperty(globalThis, "localStorage", {
        configurable: true,
        get: () => store,
    });
}

test("readAccessToken migrates the legacy key and keeps the value", async () => {
    const store = makeStorage();
    installStorage(store);
    store.setItem(LEGACY_ACCESS_KEY, "legacy-access-token");

    const { readAccessToken } = await import("@/services/api/access-token");

    expect(readAccessToken()).toBe("legacy-access-token");
    expect(store.getItem("clarkweitv.access.token")).toBe("legacy-access-token");
    expect(store.getItem(LEGACY_ACCESS_KEY)).toBeNull();
});

test("readAccessToken prefers the current key over the legacy one", async () => {
    const store = makeStorage();
    installStorage(store);
    store.setItem(LEGACY_ACCESS_KEY, "legacy-access-token");
    store.setItem("clarkweitv.access.token", "current-access-token");

    const { readAccessToken } = await import("@/services/api/access-token");

    expect(readAccessToken()).toBe("current-access-token");
    expect(store.getItem(LEGACY_ACCESS_KEY)).toBe("legacy-access-token");
});

test("writeAccessToken clears the legacy key on logout", async () => {
    const store = makeStorage();
    installStorage(store);
    store.setItem(LEGACY_ACCESS_KEY, "legacy-access-token");

    const { writeAccessToken } = await import("@/services/api/access-token");

    writeAccessToken(null);

    expect(store.getItem(LEGACY_ACCESS_KEY)).toBeNull();
    expect(store.getItem("clarkweitv.access.token")).toBeNull();
});

test("readAuthToken migrates the legacy key and keeps the value", async () => {
    const store = makeStorage();
    installStorage(store);
    store.setItem(LEGACY_AUTH_KEY, "legacy-session-token");

    const { readAuthToken } = await import("@/services/api/auth-token");

    expect(readAuthToken()).toBe("legacy-session-token");
    expect(store.getItem("clarkweitv.auth.token")).toBe("legacy-session-token");
    expect(store.getItem(LEGACY_AUTH_KEY)).toBeNull();
});

test("writeAuthToken clears the legacy key on logout", async () => {
    const store = makeStorage();
    installStorage(store);
    store.setItem(LEGACY_AUTH_KEY, "legacy-session-token");

    const { writeAuthToken } = await import("@/services/api/auth-token");

    writeAuthToken(null);

    expect(store.getItem(LEGACY_AUTH_KEY)).toBeNull();
    expect(store.getItem("clarkweitv.auth.token")).toBeNull();
});
