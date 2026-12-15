import { create } from "zustand";
import type { Theme } from "@/types";

interface UiState {
  theme: Theme;
  setTheme: (theme: Theme) => void;
  // 通用对话历史弹窗：顶部导航「历史」与页面内「查看历史记录」共用（F2）。
  generalHistoryOpen: boolean;
  setGeneralHistoryOpen: (open: boolean) => void;
}

const saved = localStorage.getItem("zhiyu-theme");
const initialTheme: Theme = saved === "light" || saved === "dark" || saved === "system" ? saved : "system";

export const useUiStore = create<UiState>((set) => ({
  theme: initialTheme,
  setTheme: (theme) => {
    localStorage.setItem("zhiyu-theme", theme);
    set({ theme });
  },
  generalHistoryOpen: false,
  setGeneralHistoryOpen: (open) => set({ generalHistoryOpen: open }),
}));
