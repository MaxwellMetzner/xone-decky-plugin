// Run the document copy during the button gesture in the Quick Access window.
export async function copyReportText (doc: Document, text: string): Promise<void> {
  let supplied = false
  const supplyText = (event: ClipboardEvent): void => {
    if (event.clipboardData == null) return
    event.clipboardData.setData('text/plain', text)
    event.preventDefault()
    supplied = true
  }
  const options = { capture: true }
  doc.addEventListener('copy', supplyText, options)
  try {
    if (doc.execCommand('copy') && supplied) return
  } catch {
    // Steam's browser may expose only the async clipboard API.
  } finally {
    doc.removeEventListener('copy', supplyText, options)
  }
  const clipboard = doc.defaultView?.navigator.clipboard
  if (clipboard == null) throw new Error('Clipboard unavailable in this window')
  await clipboard.writeText(text)
}
