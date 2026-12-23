// Keep the one-time QR secret out of HTTP URLs, page history and third-party scripts.
const params = new URLSearchParams(location.hash.slice(1));
const qr = params.get('pair');
const mode = location.hash === '#player' ? '#player' : '#remote';
history.replaceState(null, '', '/pair.html');
const $ = id => document.getElementById(id);
const lang = navigator.language.split('-')[0];
const copy = {
  th: ['จับคู่อุปกรณ์', 'กดปุ่ม QR บน Mac หรือจอหลัก แล้วกรอก PIN 6 หลัก ไม่ต้องใช้กล้อง', 'ชื่ออุปกรณ์', 'จำไว้ 30 วัน (เฉพาะ PIN จาก Mac)', 'เชื่อมต่อ', 'รหัสไม่ถูกต้องหรือหมดอายุ ขอรหัสใหม่', 'เชื่อมต่อไม่ได้ กรุณาลองอีกครั้ง'],
  de: ['Gerät koppeln', 'Auf dem Mac oder Hauptbildschirm QR wählen und hier die sechsstellige PIN eingeben. Keine Kamera nötig.', 'Gerätename', '30 Tage merken (nur mit PIN vom Mac)', 'Verbinden', 'Code ungültig oder abgelaufen. Neuen Code anfordern.', 'Keine Verbindung. Bitte erneut versuchen.'],
  en: [null, null, null, null, null, 'Invalid or expired code. Check the PIN or get a new one.', 'Could not connect. Please try again.'],
}[lang] || [];
if (copy[0]) {
  document.documentElement.lang = lang;
  ['title','hint','label','save','connect'].forEach((id, i) => $(id).textContent = copy[i]);
}
$('name').value = navigator.userAgent.match(/Windows|Android|iPhone|iPad|Macintosh|Linux/)?.[0] || 'Browser';
async function connect(code){
  $('connect').disabled = true;
  $('msg').textContent = '';
  try {
    const r = await fetch('/api/pair', {method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({code, name: $('name').value, remember: $('remember').checked})});
    if (r.ok) { location.replace('/' + mode); return; }
    $('msg').textContent = copy[5] || 'Invalid or expired code. Get a new PIN on the Mac.';
  } catch { $('msg').textContent = copy[6] || 'Could not connect. Please try again.'; }
  $('connect').disabled = false;
  $('pair').hidden = false;
  $('pin').select();
}
$('pair').onsubmit = e => { e.preventDefault(); connect($('pin').value); };
if (qr) {
  $('pair').hidden = true;
  $('remember').checked = params.get('remember') === '1';
  connect(qr);
} else $('pin').focus();
