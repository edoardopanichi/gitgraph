// node --test tests/js
'use strict';
const test = require('node:test');
const assert = require('node:assert');
const path = require('node:path');
const Diff = require(path.join(__dirname, '..', '..', 'src', 'gitgraph', 'web', 'diff.js'));

const TEXT = [
  'diff --git a/x.c b/x.c',
  'index 1..2 100644',
  '--- a/x.c',
  '+++ b/x.c',
  '@@ -10,4 +10,5 @@ int main(void)',
  ' keep();',
  '-  value = old_name(1);',
  '+  value = new_name(1);',
  '+  added_line();',
  ' tail();',
  '\\ No newline at end of file',
  '@@ -40 +41 @@',
  '-gone',
  '+<b>here</b>',
  '',
].join('\n');

test('parse numbers the lines of each side', () => {
  const h = Diff.parse(TEXT);
  assert.strictEqual(h.length, 2);
  assert.strictEqual(h[0].ctx, 'int main(void)');
  assert.deepStrictEqual(h[0].lines.map((l) => [l.t, l.o, l.n]), [
    [' ', 10, 10], ['-', 11, 0], ['+', 0, 11], ['+', 0, 12], [' ', 12, 13], ['\\', 0, 0],
  ]);
  assert.deepStrictEqual(h[1].lines.map((l) => [l.t, l.o, l.n]), [['-', 40, 0], ['+', 0, 41]]);
  assert.deepStrictEqual(Diff.stats(h), { added: 3, deleted: 2 });
});

test('changed part of a line', () => {
  assert.deepStrictEqual(Diff.changedSpan('  value = old_name(1);', '  value = new_name(1);'), [10, 9]);
  assert.deepStrictEqual(Diff.changedSpan('abc', 'abc'), [3, 0]);
  assert.deepStrictEqual(Diff.changedSpan('', 'x'), [0, 0]);
});

test('inline view marks only the changed words, escapes everything', () => {
  const html = Diff.render({ text: TEXT }, 'inline');
  assert.ok(html.includes('<table class="diff inline">'));
  assert.ok(html.includes('<em>old</em>') && html.includes('<em>new</em>'));
  assert.ok(html.includes('&lt;b&gt;here&lt;/b&gt;') && !html.includes('<b>here'));
  assert.ok(html.includes('No newline at end of file'));
});

test('split view pairs removed and added lines side by side', () => {
  const html = Diff.render({ text: TEXT }, 'split');
  const rows = html.split('<tr').length - 1;
  // 2 hunk headers + keep, (old|new), (blank|added), tail, no-newline, (gone|here)
  assert.strictEqual(rows, 8);
  assert.ok(html.includes('class="no de"'));
});

test('messages instead of a diff', () => {
  assert.match(Diff.render({ binary: true }), /Binary/);
  assert.match(Diff.render({ tooLarge: true, bytes: 4096000 }), /too large.*4000 KB/);
  assert.match(Diff.render({ text: '' }), /No text changes/);
  assert.match(Diff.render({ error: 'Permission <denied>' }), /Permission &lt;denied&gt;/);
});

test('the changed part never splits an emoji', () => {
  const [p, s] = Diff.changedSpan('x \u{1F600} y', 'x \u{1F601} y');
  assert.strictEqual(p, 2);
  assert.strictEqual(s, 2);
});

test('a type change (two diff sections) shows no header lines as content', () => {
  const text = 'diff --git a/f b/f\ndeleted file mode 100644\n--- a/f\n+++ /dev/null\n@@ -1 +0,0 @@\n-old\n' +
    'diff --git a/f b/f\nnew file mode 120000\n--- /dev/null\n+++ b/f\n@@ -0,0 +1 @@\n+target\n\\ No newline at end of file\n';
  const hunks = Diff.parse(text);
  assert.strictEqual(hunks.length, 2);
  assert.ok(hunks.every(h => h.lines.every(l => !/^(iff|-- |\+\+ )/.test(l.text))));
});
