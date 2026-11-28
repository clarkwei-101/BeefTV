import { create } from "zustand";
import { persist } from "zustand/middleware";

export type ThemeName = "light" | "dark";

export function normalizeTheme(value: unknown): ThemeName {
    // White & Blue 主题：全站只有浅色一档。任何历史深色或非法持久化值都回落浅色。
    return "light";
}

type ThemeStore = {
    theme: ThemeName;
    setTheme: (theme?: string) => void;
};

export const useThemeStore = create<ThemeStore>()(
    persist(
        (set) => ({
            theme: "light",
            setTheme: () => set({ theme: "light" }),
        }),
        {
            name: "infinite-canvas:theme_store",
            // 持久化恢复校验：旧版本写坏的深色值一律回落 light，
            // 避免 canvasThemes[非法值] = undefined 触发 "reading 'node'" 崩溃
            merge: (persisted, current) => ({ ...current, theme: normalizeTheme((persisted as Partial<ThemeStore> | null)?.theme) }),
        },
    ),
);
