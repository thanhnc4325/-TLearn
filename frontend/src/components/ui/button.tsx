import * as React from "react";
import { Slot } from "@radix-ui/react-slot";
import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "@/lib/utils";

const buttonVariants = cva(
  "inline-flex items-center justify-center gap-2 whitespace-nowrap rounded-lg text-sm font-semibold transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500 disabled:pointer-events-none disabled:opacity-50 select-none cursor-pointer",
  {
    variants: {
      variant: {
        default: "bg-indigo-600 text-white shadow hover:bg-indigo-700 active:bg-indigo-800",
        destructive: "bg-red-500 text-white shadow-sm hover:bg-red-600",
        outline: "border border-slate-200 bg-white shadow-sm hover:bg-slate-50 hover:text-slate-900 text-slate-700",
        secondary: "bg-slate-100 text-slate-800 shadow-sm hover:bg-slate-200",
        ghost: "hover:bg-slate-100 hover:text-slate-900 text-slate-600",
        link: "text-indigo-600 underline-offset-4 hover:underline",
        subtle: "bg-indigo-50 text-indigo-700 hover:bg-indigo-100",
      },
      size: {
        // Button text size is set per-variant, not in the base class: the
        // default/lg sizes land at the top of the "nút bấm 14-16px"
        // target (text-base=16px) since they're the most common and most
        // prominent buttons app-wide; `sm` stays a size step down
        // (text-sm=14px, the target's own bottom edge) rather than the
        // old text-xs, which was below the button-text target entirely.
        // Heights (h-9/h-8/h-11) are unitless numbers on the shared
        // --spacing scale (see globals.css) -- bumping that token already
        // grows all of these proportionally without any change here.
        default: "h-9 px-4 py-2 text-base",
        sm: "h-8 rounded-md px-3 text-sm",
        lg: "h-11 rounded-lg px-8 text-base",
        icon: "h-9 w-9",
        iconSm: "h-7 w-7 p-0",
      },
    },
    defaultVariants: {
      variant: "default",
      size: "default",
    },
  }
);

export interface ButtonProps
  extends React.ButtonHTMLAttributes<HTMLButtonElement>,
    VariantProps<typeof buttonVariants> {
  asChild?: boolean;
}

const Button = React.forwardRef<HTMLButtonElement, ButtonProps>(
  ({ className, variant, size, asChild = false, ...props }, ref) => {
    const Comp = asChild ? Slot : "button";
    return (
      <Comp
        className={cn(buttonVariants({ variant, size, className }))}
        ref={ref}
        {...props}
      />
    );
  }
);
Button.displayName = "Button";

export { Button, buttonVariants };

