import { Outlet } from "react-router-dom";
import { TopNav } from "./TopNav";

export function AppShell() {
  return <div className="shell"><div className="shell-body"><TopNav /><Outlet /></div></div>;
}
