/**
 * The files a page hands to the person, as a test reads them back. The browser keeps a file it
 * was handed at an address of its own and then opens a save dialog; neither is to be had in a
 * test browser, so the two are replaced for as long as a test holds the capture: each file is
 * kept by the name it was saved under, and its text can be read as the person would read it.
 */

/** The files a page saved while the capture was in place. */
export interface SavedFiles {
  /** The names the files were saved under, in order. */
  readonly names: readonly string[]
  /** The media type each file was written with. */
  readonly mimes: readonly string[]
  /** The addresses the browser was asked to make for the files it holds. */
  readonly objectUrls: readonly string[]
  /** The address of each save: one the browser holds for a file, or a data address. */
  readonly addresses: readonly string[]
  /** The addresses let go again. */
  readonly revoked: readonly string[]
  /** The text of the file saved under `name`. */
  textOf(name: string): Promise<string>
  /** Puts the browser's own ways of saving back. */
  restore(): void
}

/** Keeps every file a page saves from now on, until the capture's `restore`. */
export function captureSavedFiles(): SavedFiles {
  const blobs = new Map<string, Blob>()
  const names: string[] = []
  const mimes: string[] = []
  const objectUrls: string[] = []
  const addresses: string[] = []
  const revoked: string[] = []
  const browserCreateObjectUrl = URL.createObjectURL
  const browserRevokeObjectUrl = URL.revokeObjectURL
  const browserAnchorClick = HTMLAnchorElement.prototype.click

  URL.createObjectURL = (object: Blob | MediaSource): string => {
    const address = `blob:console/${objectUrls.length + 1}`
    objectUrls.push(address)
    if (object instanceof Blob) {
      blobs.set(address, object)
    }
    return address
  }
  URL.revokeObjectURL = (address: string): void => {
    revoked.push(address)
  }
  HTMLAnchorElement.prototype.click = function click(this: HTMLAnchorElement): void {
    names.push(this.download)
    addresses.push(this.href)
    const blob = blobs.get(this.href)
    if (blob !== undefined) {
      mimes.push(blob.type)
    } else {
      // A data address carries its media type before its content.
      mimes.push(decodeURIComponent(this.href.slice("data:".length, this.href.indexOf(","))))
    }
  }

  return {
    names,
    mimes,
    objectUrls,
    addresses,
    revoked,
    textOf: (name: string) => {
      const index = names.indexOf(name)
      const address = index < 0 ? undefined : addresses[index]
      const blob = address === undefined ? undefined : blobs.get(address)
      if (blob !== undefined) {
        return blobText(blob)
      }
      if (address !== undefined && address.startsWith("data:")) {
        return Promise.resolve(decodeURIComponent(address.slice(address.indexOf(",") + 1)))
      }
      return Promise.reject(new Error(`no file was saved as ${name}`))
    },
    restore: () => {
      URL.createObjectURL = browserCreateObjectUrl
      URL.revokeObjectURL = browserRevokeObjectUrl
      HTMLAnchorElement.prototype.click = browserAnchorClick
    },
  }
}

/** The text a file holds, read as a person's editor reads it. */
export function blobText(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => {
      resolve(String(reader.result))
    }
    reader.onerror = () => {
      reject(reader.error ?? new Error("the file could not be read"))
    }
    reader.readAsText(blob)
  })
}
