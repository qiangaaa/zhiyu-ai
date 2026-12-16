import { useEffect } from "react";
import { AppRouter } from "@/router";
import { useAuth } from "@/hooks/useAuth";
import { BootLoadingOverlay } from "@/components/layout/BootLoadingOverlay";

export default function App() {
  const { bootstrap } = useAuth();
  useEffect(() => { void bootstrap(); }, [bootstrap]);
  return (
    <>
      <AppRouter />
      <BootLoadingOverlay />
    </>
  );
}
