import type { ButtonHTMLAttributes, PropsWithChildren } from "react";
import { cn } from "@/lib/utils";

type Props = PropsWithChildren<ButtonHTMLAttributes<HTMLButtonElement> & {
  variant?: "primary" | "ghost" | "soft" | "danger";
  size?: "sm" | "md";
}>;

export function Button({ variant = "primary", size = "md", className, type = "button", ...props }: Props) {
  return <button type={type} className={cn("btn", `btn-${variant}`, size === "sm" && "btn-sm", className)} {...props} />;
}
