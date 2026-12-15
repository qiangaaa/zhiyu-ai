import type { PropsWithChildren } from "react";

export function PageHeader({ title, description, children }: PropsWithChildren<{ title: string; description: string }>) {
  return <div className="page-head"><div><h1>{title}</h1><p>{description}</p></div>{children && <div className="head-actions">{children}</div>}</div>;
}
