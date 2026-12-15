import { cn } from "@/lib/utils";

interface IconProps { name: string; size?: "sm" | "lg" | "xl"; className?: string; logo?: boolean }
export function Icon({ name, size, className, logo = false }: IconProps) {
  return <svg aria-hidden="true" className={cn("icon", size, logo && "logo-icon", className)}><use href={`#i-${name}`} /></svg>;
}
