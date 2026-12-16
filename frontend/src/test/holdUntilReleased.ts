/** A wait that ends only when the test calls `release`, so a test decides when an answer arrives. */
export function holdUntilReleased() {
  let release: () => void = () => undefined
  const released = new Promise<void>((resolve) => {
    release = resolve
  })
  return { released, release }
}
