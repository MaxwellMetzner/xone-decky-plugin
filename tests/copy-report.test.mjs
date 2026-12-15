import { strict as assert } from 'node:assert'
import { test } from 'node:test'
import { copyReportText } from '../src/copy-report.ts'

const report = 'Xone diagnostics\nfirmware: degraded'

test('copy supplies the prepared report during the click and removes its listener', async () => {
  const doc = new EventTarget()
  let copied
  doc.execCommand = command => {
    assert.equal(command, 'copy')
    const e = new Event('copy', { cancelable: true })
    e.clipboardData = { setData (format, text) { assert.equal(format, 'text/plain'); copied = text } }
    doc.dispatchEvent(e)
    return e.defaultPrevented
  }
  const pending = copyReportText(doc, report)
  assert.equal(copied, report)
  await pending
  copied = undefined
  assert.equal(doc.execCommand('copy'), false)
  assert.equal(copied, undefined)
})

test('a document command without a copy event falls back to the same window clipboard', async () => {
  const doc = new EventTarget()
  doc.execCommand = () => true
  let copied
  doc.defaultView = { navigator: { clipboard: { async writeText (text) { copied = text } } } }
  await copyReportText(doc, report)
  assert.equal(copied, report)
})

test('unavailable and denied clipboard writes propagate to the panel', async () => {
  const doc = new EventTarget()
  await assert.rejects(copyReportText(doc, report), /unavailable/)
  doc.defaultView = { navigator: { clipboard: { async writeText () { throw new Error('denied') } } } }
  await assert.rejects(copyReportText(doc, report), /denied/)
})
