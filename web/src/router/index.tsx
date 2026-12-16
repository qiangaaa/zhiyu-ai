import type { PropsWithChildren } from "react";
import { Navigate, Route, Routes } from "react-router-dom";
import { AppShell } from "@/components/layout/AppShell";
import { LoginPage } from "@/features/auth/LoginPage";
import { RegisterPage } from "@/features/auth/RegisterPage";
import { UserAdminPage } from "@/features/admin/UserAdminPage";
import { SystemNoticeAdminPage } from "@/features/admin/SystemNoticeAdminPage";
import { WorkshopShell } from "@/components/layout/WorkshopShell";
import { StudioHomePage } from "@/features/studio/StudioHomePage";
import { StudioWorkspacePage } from "@/features/studio/StudioWorkspacePage";
import { SettingsPage } from "@/features/settings/SettingsPage";
import { KnowledgeBasePage } from "@/features/placeholder/KnowledgeBasePage";
import { StudioEditorPage } from "@/features/studio/StudioEditorPage";
import { AppChatPage } from "@/features/studio/AppChatPage";
import { ChatPage } from "@/features/chat/ChatPage";
import { InternalKnowledgePage } from "@/features/studio/InternalKnowledgePage";
import { AccountPage } from "@/features/account/AccountPage";
import { CollabPage } from "@/features/collab/CollabPage";
import { AgentWorkbenchPage } from "@/features/agent/AgentWorkbenchPage";
import { FEATURES } from "@/config/features";
import { useAuth } from "@/hooks/useAuth";
import { landingPath } from "@/lib/landing";

function RequireAuth({ children }: PropsWithChildren) {
  const { user, initialized } = useAuth();
  if (!initialized) return <div className="loading-screen">正在恢复本地登录状态…</div>;
  return user ? children : <Navigate to="/login" replace />;
}

function LoginRoute() {
  const { user, settings, initialized } = useAuth();
  if (!initialized) return <div className="loading-screen">正在加载…</div>;
  if (!user) return <LoginPage />;
  return <Navigate to={landingPath(settings?.default_landing_page)} replace />;
}

function RequireAdmin({ children }: PropsWithChildren) {
  const { user, initialized } = useAuth();
  if (!initialized) return <div className="loading-screen">正在加载…</div>;
  if (!user) return <Navigate to="/login" replace />;
  if (user.role !== "admin") return <Navigate to="/chat" replace />;
  return <>{children}</>;
}

function RegisterRoute() {
  const { user, initialized } = useAuth();
  if (!initialized) return <div className="loading-screen">正在加载…</div>;
  if (user) return <Navigate to="/chat" replace />;
  return <RegisterPage />;
}

function LandingRedirect() {
  const { user, settings, initialized } = useAuth();
  if (!initialized) return <div className="loading-screen">正在加载…</div>;
  if (!user) return <Navigate to="/login" replace />;
  return <Navigate to={landingPath(settings?.default_landing_page)} replace />;
}

export function AppRouter() {
  return <Routes>
    <Route path="/login" element={<LoginRoute />} />
    <Route path="/register" element={<RegisterRoute />} />
    <Route path="/portal" element={<Navigate to="/chat" replace />} />
    <Route path="/chat" element={<RequireAuth><ChatPage /></RequireAuth>} />
    <Route element={<RequireAuth><WorkshopShell /></RequireAuth>}>
      <Route path="/studio" element={<StudioHomePage />} />
      <Route path="/studio/workspace" element={<StudioWorkspacePage />} />
      <Route path="/studio/kb" element={<KnowledgeBasePage />} />
      <Route path="/studio/kb/internal" element={<RequireAdmin><InternalKnowledgePage /></RequireAdmin>} />
      <Route path="/chat/knowledge" element={<RequireAdmin><Navigate to="/studio/kb/internal" replace /></RequireAdmin>} />
      <Route path="/studio/create" element={<StudioEditorPage />} />
      <Route path="/studio/app/:id/edit" element={<StudioEditorPage />} />
      <Route path="/studio/app/:id/chat" element={<AppChatPage />} />
      {FEATURES.collab && <Route path="/collab" element={<Navigate to="/collab/contacts" replace />} />}
      {FEATURES.collab && <Route path="/collab/chats" element={<CollabPage />} />}
      {FEATURES.collab && <Route path="/collab/chats/:conversationId" element={<CollabPage />} />}
      {FEATURES.collab && <Route path="/collab/contacts" element={<CollabPage />} />}
      {FEATURES.agent && <Route path="/agent" element={<AgentWorkbenchPage />} />}
      {FEATURES.agent && <Route path="/agent/tasks/:taskId" element={<AgentWorkbenchPage />} />}
      {FEATURES.agent && <Route path="/agent/builder" element={<Navigate to="/agent" replace />} />}
      {FEATURES.agent && <Route path="/agent/builder/:agentId" element={<Navigate to="/agent" replace />} />}
    </Route>
    <Route element={<RequireAuth><AppShell /></RequireAuth>}>
      <Route path="/account" element={<AccountPage />} />
      <Route path="/settings" element={<SettingsPage />} />
    <Route path="/admin/users" element={<RequireAdmin><UserAdminPage /></RequireAdmin>} />
    <Route path="/admin/notices" element={<RequireAdmin><SystemNoticeAdminPage /></RequireAdmin>} />
    </Route>
    <Route path="/" element={<LandingRedirect />} />
    <Route path="*" element={<LandingRedirect />} />
  </Routes>;
}
