/**
 * The way the workbench hands a file to the person: as the console's other exports do, through a
 * file the browser holds, or through its text as a data address where the browser keeps none.
 */

/** The text of a file, read the way this browser lets one be read. */
export function fileText(file: Blob): Promise<string> {
  if (typeof file.text === "function") {
    return file.text()
  }
  // A browser whose files cannot be read as text hands them to its file reader.
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(String(reader.result))
    reader.onerror = () => reject(reader.error ?? new Error("the file could not be read"))
    reader.readAsText(file)
  })
}

/** Hands a file to the person under a name, with the text it holds. */
export function downloadText(filename: string, text: string, mime: string): void {
  const link = document.createElement("a")
  link.download = filename
  if (typeof URL.createObjectURL === "function") {
    const address = URL.createObjectURL(new Blob([text], { type: mime }))
    link.href = address
    link.click()
    // The browser reads the file from the address a moment after the click.
    window.setTimeout(() => URL.revokeObjectURL(address), 1000)
    return
  }
  link.href = `data:${mime},${encodeURIComponent(text)}`
  link.click()
}
