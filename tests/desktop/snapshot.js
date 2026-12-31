const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const native = window.webkit.messageHandlers.circuit;
try {
  for (let i = 0; i < 100 && !document.querySelector('#values tr'); i++) await wait(30);
  if (!snapshot || !document.getElementById('input').hidden || document.getElementById('run').disabled)
    throw Error('not a snapshot');
  const buttons = document.querySelectorAll('.signal button');
  const i = buttons.length - 1;
  buttons[i].click();
  if (plot.v.kind === 'ac') document.getElementById('phase').click();
  if (plot.v.kind === 'tran') {
    await wait(150);
    await host('capture', { name: '05-bridge' });
    if (!document.querySelector('#status').textContent.includes('只读')) throw Error('status');
  }
  document.getElementById('run').click();
} catch (e) {
  native.postMessage({ action: 'finish', ok: false, text: String(e) + '\n' + e.stack });
}
