import { afterAll, beforeAll, expect, test } from "bun:test";
import { existsSync } from "node:fs";
import { chromium, type Browser, type Page } from "playwright";

const globalsCss = await Bun.file(new URL("../src/styles/globals.css", import.meta.url)).text();
const workspaceCss = await Bun.file(new URL("../src/styles/workspace-product.css", import.meta.url)).text();
const homeCss = await Bun.file(new URL("../src/pages/home/home-dashboard.css", import.meta.url)).text();

let browser: Browser;
let page: Page;

beforeAll(async () => {
    const executablePath = [process.env.CHROME_PATH, "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"].find((path): path is string => Boolean(path && existsSync(path)));
    browser = await chromium.launch({ headless: true, executablePath });
    page = await browser.newPage();
}, 30_000);

afterAll(async () => {
    await browser?.close();
}, 30_000);

async function readPalette({ home, width = 1440 }: { home: boolean; width?: number }) {
    await page.setViewportSize({ width, height: 900 });
    await page.setContent(`
        <html class=""><head><style>${globalsCss}\n${workspaceCss}\n${homeCss}</style></head>
        <body><div class="app-user-workspace app-product-workspace ${home ? "app-home-route" : ""}">
            <div class="app-workspace-shell">
                <aside class="app-workspace-sidebar"><div class="app-workspace-sidebar-nav"></div><div class="app-workspace-sidebar-footer"></div></aside>
                <div class="app-workspace-stage"><main class="clarkweitv-home">
                    <div class="clarkweitv-home-hero"></div><div class="clarkweitv-capability-icon"></div><div class="clarkweitv-recent-card"></div>
                    <div class="project-library-card"></div><div class="libtv-create-project-card"></div><div class="libtv-folder-card-cover"></div>
                    <div class="assets-library-page"><div class="canvas-library-frame"></div><div class="assets-inline-search"></div></div>
                    <div class="settings-page"><div class="settings-library-frame"><div class="settings-channel"></div></div></div>
                </main></div>
            </div>
        </div></body></html>
    `);
    return page.evaluate(() => {
        const background = (selector: string) => getComputedStyle(document.querySelector(selector)!).backgroundColor;
        return {
            stage: background(".app-workspace-stage"),
            sidebar: background(".app-workspace-sidebar"),
            sidebarNav: background(".app-workspace-sidebar-nav"),
            sidebarFooter: background(".app-workspace-sidebar-footer"),
            hero: background(".clarkweitv-home-hero"),
            capability: background(".clarkweitv-capability-icon"),
            recent: background(".clarkweitv-recent-card"),
            projectCard: background(".project-library-card"),
            projectCreateCard: background(".libtv-create-project-card"),
            assetFrame: background(".assets-library-page .canvas-library-frame"),
            modelFrame: background(".settings-library-frame"),
            modelChannel: background(".settings-channel"),
        };
    });
}

// The workspace ships a single White + Blue palette, so home, projects, assets
// and model settings all resolve to the same light surfaces. There is no dark
// variant any more: a stray `.dark` class on <html> must not change any of it.
test("workspace keeps home, projects, assets and model settings on one white palette", async () => {
    const expected = {
        stage: "rgb(248, 250, 252)",
        sidebar: "rgb(241, 245, 249)",
        sidebarNav: "rgb(241, 245, 249)",
        sidebarFooter: "rgb(241, 245, 249)",
        hero: "rgb(241, 245, 249)",
        capability: "rgb(241, 245, 249)",
        recent: "rgb(255, 255, 255)",
        projectCard: "rgb(255, 255, 255)",
        projectCreateCard: "rgb(241, 245, 249)",
        assetFrame: "rgb(255, 255, 255)",
        modelFrame: "rgb(255, 255, 255)",
        modelChannel: "rgb(255, 255, 255)",
    };
    for (const width of [1440, 840]) {
        expect(await readPalette({ home: true, width })).toEqual(expected);
        expect(await readPalette({ home: false, width })).toEqual(expected);
    }
});

test("project folder and asset search stay on the light blue-tinted fills", async () => {
    await readPalette({ home: false });
    const colors = await page.evaluate(() => ({
        folder: getComputedStyle(document.querySelector(".libtv-folder-card-cover")!).backgroundImage,
        search: getComputedStyle(document.querySelector(".assets-inline-search")!).backgroundColor,
    }));
    const folderTop = colors.folder.match(/rgb\((\d+),\s*(\d+),\s*(\d+)\)/);
    expect(folderTop).not.toBeNull();
    expect(Number(folderTop![1])).toBeGreaterThanOrEqual(239);
    expect(colors.search).toBe("rgb(241, 245, 249)");
});
