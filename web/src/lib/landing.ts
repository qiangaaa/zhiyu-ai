import type { LandingPage } from "@/types";

/** 把用户保存的落地偏好映射为路由；普通用户默认进入通用对话。 */
export function landingPath(page: LandingPage | undefined): string {
  switch (page) {
    case "studio": return "/studio";
    case "chat": return "/chat";
    case "admin": return "/admin/users";
    default: return "/chat";
  }
}
