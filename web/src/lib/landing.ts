import type { LandingPage } from "@/types";

/** Map a user's saved landing preference to a route (admin is guarded by RequireAdmin). */
export function landingPath(page: LandingPage | undefined): string {
  switch (page) {
    case "studio": return "/studio";
    case "chat": return "/chat";
    case "admin": return "/admin/users";
    default: return "/portal";
  }
}
