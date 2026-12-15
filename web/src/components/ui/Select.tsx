import { useEffect, useLayoutEffect, useRef, useState, type CSSProperties, type KeyboardEvent as ReactKeyboardEvent } from "react";
import { createPortal } from "react-dom";
import { cn } from "@/lib/utils";
import "./select.css";

export interface SelectOption {
  value: string;
  label: string;
  disabled?: boolean;
}

interface SelectProps {
  value: string;
  options: SelectOption[];
  onChange: (value: string) => void;
  placeholder?: string;
  disabled?: boolean;
  className?: string;
  style?: CSSProperties;
  ariaLabel?: string;
}

/** 统一的自定义下拉框：弹层渲染到 body，避免被表格、弹窗或滚动容器裁切。 */
export function Select({ value, options, onChange, placeholder = "请选择", disabled = false, className, style, ariaLabel }: SelectProps) {
  const [open, setOpen] = useState(false);
  const [rect, setRect] = useState<DOMRect | null>(null);
  const [activeIndex, setActiveIndex] = useState(-1);
  const rootRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const selectedIndex = options.findIndex((option) => option.value === value);
  const selected = selectedIndex >= 0 ? options[selectedIndex] : null;

  const updateRect = () => {
    const next = triggerRef.current?.getBoundingClientRect();
    if (next) setRect(next);
  };

  const openMenu = () => {
    if (disabled) return;
    updateRect();
    const firstEnabled = options.findIndex((option) => !option.disabled);
    setActiveIndex(selectedIndex >= 0 ? selectedIndex : firstEnabled);
    setOpen(true);
  };

  const closeMenu = (focusTrigger = false) => {
    setOpen(false);
    if (focusTrigger) triggerRef.current?.focus();
  };

  useLayoutEffect(() => {
    if (!open) return;
    updateRect();
    window.addEventListener("resize", updateRect);
    return () => window.removeEventListener("resize", updateRect);
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const onPointerDown = (event: MouseEvent) => {
      const target = event.target as Node;
      if (rootRef.current?.contains(target) || menuRef.current?.contains(target)) return;
      setOpen(false);
    };
    const onScroll = (event: Event) => {
      const target = event.target;
      if (target instanceof Node && menuRef.current?.contains(target)) return;
      setOpen(false);
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setOpen(false);
        triggerRef.current?.focus();
      }
    };
    document.addEventListener("mousedown", onPointerDown);
    document.addEventListener("scroll", onScroll, true);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("mousedown", onPointerDown);
      document.removeEventListener("scroll", onScroll, true);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [open]);

  const moveActive = (delta: number) => {
    if (options.length === 0) return;
    let index = activeIndex;
    for (let count = 0; count < options.length; count++) {
      index = (index + delta + options.length) % options.length;
      if (!options[index]?.disabled) {
        setActiveIndex(index);
        return;
      }
    }
  };

  const choose = (option: SelectOption | undefined) => {
    if (!option || option.disabled) return;
    onChange(option.value);
    setOpen(false);
    triggerRef.current?.focus();
  };

  const onTriggerKeyDown = (event: ReactKeyboardEvent<HTMLButtonElement>) => {
    if (disabled) return;
    if (event.key === "ArrowDown") {
      event.preventDefault();
      if (!open) openMenu();
      else moveActive(1);
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      if (!open) openMenu();
      else moveActive(-1);
    } else if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      if (!open) openMenu();
      else choose(options[activeIndex]);
    } else if (event.key === "Escape" && open) {
      event.preventDefault();
      closeMenu(true);
    } else if (event.key === "Tab") {
      setOpen(false);
    }
  };

  const spaceBelow = rect ? window.innerHeight - rect.bottom : 0;
  const openUp = Boolean(rect && spaceBelow < 240 && rect.top > spaceBelow);
  const menuWidth = rect ? Math.min(Math.max(rect.width, 180), 360) : 0;
  const menuLeft = rect ? Math.min(rect.left, Math.max(8, window.innerWidth - menuWidth - 12)) : 0;
  const menuMaxHeight = rect
    ? Math.max(140, Math.min(320, (openUp ? rect.top : window.innerHeight - rect.bottom) - 16))
    : 240;

  return (
    <div ref={rootRef} className={cn("ui-select", open && "open", className)} style={style} onClick={(event) => event.stopPropagation()}>
      <button
        ref={triggerRef}
        type="button"
        className="ui-select-trigger"
        disabled={disabled}
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-label={ariaLabel}
        onClick={() => (open ? closeMenu(true) : openMenu())}
        onKeyDown={onTriggerKeyDown}
      >
        <span className={cn("ui-select-value", !selected && "ui-select-placeholder")}>{selected?.label ?? placeholder}</span>
        <svg className="ui-select-caret" viewBox="0 0 16 16" aria-hidden="true">
          <path d="M4 6l4 4 4-4" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
        </svg>
      </button>
      {open && rect && createPortal(
        <div
          ref={menuRef}
          className="ui-select-menu"
          role="listbox"
          aria-label={ariaLabel}
          style={{
            left: menuLeft,
            width: menuWidth,
            top: openUp ? undefined : rect.bottom + 6,
            bottom: openUp ? window.innerHeight - rect.top + 6 : undefined,
            maxHeight: menuMaxHeight,
          }}
          onClick={(event) => event.stopPropagation()}
        >
          {options.length === 0
            ? <div className="ui-select-empty">暂无可选项</div>
            : options.map((option, index) => (
                <button
                  key={option.value}
                  type="button"
                  role="option"
                  aria-selected={option.value === value}
                  className={cn(
                    "ui-select-option",
                    option.value === value && "selected",
                    index === activeIndex && "active",
                    option.disabled && "disabled",
                  )}
                  disabled={option.disabled}
                  onMouseEnter={() => !option.disabled && setActiveIndex(index)}
                  onClick={() => choose(option)}
                >
                  <span>{option.label}</span>
                  {option.value === value && (
                    <svg className="ui-select-check" viewBox="0 0 16 16" aria-hidden="true">
                      <path d="M3.5 8.4l3 3 6-6.5" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
                    </svg>
                  )}
                </button>
              ))}
        </div>,
        document.body,
      )}
    </div>
  );
}
