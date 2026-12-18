// Regenerates dump_small.txt with the picker's engine and dump.js's show():
//   node dump_small.gen.js <path to picker/engine.js> > dump_small.txt
// The lines below are mirrored in test_cells.py (small_lines).
const fs = require('fs'), vm = require('vm');
const sb = {}; sb.window = sb;
vm.createContext(sb);
vm.runInContext(fs.readFileSync(process.argv[2], 'utf8'), sb);
const { L, fit } = sb.T;
const GREY = 'grey';
const lines = [
  L().add(' swd ', 'dark', 'peach', 'b').add('  ').add('\u{F0BC9} 3', 'blue').right(L().add('12:04', 'overlay1'), 20),
  L(GREY).add(' ').add(fit('a long agent title here', 12), 'text', null, 'b').to(20),
  L().add('\u{251C} ').add('run', 'blue').add(fit('ab', 6, 'r')).add(fit('x', 5, 'c')),
  L().add('0123456789').cat(L(GREY).add('abcdefghijkl')),
  L().add('over the right edge, twenty+', 'text'),
  L().add('cut me please', 'text').cut(8),
  L().add('\u{2588}\u{2588}\u{2591}\u{2591}', 'green'),
];
const txt = l => l.r.map(r => r[0]).join('');
const show = (lines, cols, rows) => {
  lines.slice(0, rows).forEach(l => {
    const t = txt(l), w = Array.from(t).length;
    console.log((w > cols ? '!' : ' ') + String(w).padStart(3) + '|' + t + '|');
  });
  if (lines.length > rows) console.log(`  ... ${lines.length - rows} rows cut`);
};
show(lines, 20, 6);
