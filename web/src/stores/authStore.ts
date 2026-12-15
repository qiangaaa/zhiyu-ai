import { create } from "zustand";
import { authApi, onSessionExpired, userApi } from "@/lib/api";
import { queryClient } from "@/providers/QueryProvider";
import type { LandingPage, Theme, User, UserSettings } from "@/types";
import { useUiStore } from "./uiStore";

interface AuthState {
  user: User | null;
  settings: UserSettings | null;
  initialized: boolean;
  loading: boolean;
  bootstrap: () => Promise<void>;
  login: (username: string, password: string, remember: boolean) => Promise<UserSettings>;
  logout: () => Promise<void>;
  saveSettings: (patch: { theme?: Theme; language?: "zh-CN" | "en-US"; default_landing_page?: LandingPage }) => Promise<UserSettings>;
}

function applyAuth(user: User, settings: UserSettings) {
  useUiStore.getState().setTheme(settings.theme);
  return { user, settings };
}

export const useAuthStore = create<AuthState>((set, get) => ({
  user: null,
  settings: null,
  initialized: false,
  loading: false,
  bootstrap: async () => {
    if (get().initialized) return;
    try {
      const data = await authApi.refresh();
      set(applyAuth(data.user, data.settings));
    } catch {
      set({ user: null, settings: null });
    } finally {
      set({ initialized: true });
    }
  },
  login: async (username, password, remember) => {
    set({ loading: true });
    try {
      const data = await authApi.login(username, password, remember);
      queryClient.clear();
      set({ ...applyAuth(data.user, data.settings), initialized: true });
      return data.settings;
    } finally {
      set({ loading: false });
    }
  },
  logout: async () => {
    try {
      await authApi.logout();
    } finally {
      queryClient.clear();
      set({ user: null, settings: null });
    }
  },
  saveSettings: async (patch) => {
    const previous = get().settings;
    if (patch.theme) useUiStore.getState().setTheme(patch.theme);
    try {
      const settings = await userApi.patchSettings(patch);
      set({ settings });
      return settings;
    } catch (error) {
      if (previous) useUiStore.getState().setTheme(previous.theme);
      throw error;
    }
  },
}));

onSessionExpired(() => {
  queryClient.clear();
  useAuthStore.setState({ user: null, settings: null });
});
