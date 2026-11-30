import "react"

// CSS custom properties set through `style` (the shadcn toggle group's `--gap`), typed here so
// no `as React.CSSProperties` cast is needed.
declare module "react" {
  interface CSSProperties {
    "--gap"?: number
  }
}
