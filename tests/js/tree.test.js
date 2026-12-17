// node --test tests/js
'use strict';
const test = require('node:test');
const assert = require('node:assert');
const path = require('node:path');
const Tree = require(path.join(__dirname, '..', '..', 'src', 'gitgraph', 'web', 'tree.js'));

const FILES = [
  { path: 'src/main/java/com/app/Main.java', added: 3, deleted: 1, status: 'M' },
  { path: 'src/main/java/com/app/Util.java', added: 10, deleted: 0, status: 'A' },
  { path: 'src/test/AppTest.java', added: 0, deleted: 4, status: 'D' },
  { path: 'README.md', added: 1, deleted: 1, status: 'M' },
  { path: 'assets/logo.png', added: null, deleted: null, status: 'M' },
  { path: 'b.txt', added: 1, deleted: 0, status: 'R', from: 'a.txt' },
];

test('folders come first, sorted, with summed counts', () => {
  const root = Tree.build(FILES);
  assert.deepStrictEqual(root.dirs.map((d) => d.name), ['assets', 'src']);
  assert.deepStrictEqual(root.files.map((f) => f.name), ['b.txt', 'README.md']);
  const src = root.dirs[1];
  assert.strictEqual(src.count, 3);
  assert.strictEqual(src.added, 13);
  assert.strictEqual(src.deleted, 5);
  assert.strictEqual(root.dirs[0].binary, 1);
});

test('a chain of single folders is one line', () => {
  const src = Tree.build(FILES).dirs[1];
  assert.deepStrictEqual(src.dirs.map((d) => d.name), ['main/java/com/app', 'test']);
  assert.strictEqual(src.dirs[0].path, 'src/main/java/com/app');
  assert.deepStrictEqual(Tree.dirPaths(Tree.build(FILES)), ['assets', 'src', 'src/main/java/com/app', 'src/test']);
});

test('folders start collapsed; expanded ones show their files', () => {
  const root = Tree.build(FILES);
  let html = Tree.render(root, { expanded: new Set() });
  assert.ok(!html.includes('Main.java'));
  assert.ok(html.includes('README.md') && html.includes('aria-expanded="false"'));
  html = Tree.render(root, { expanded: new Set(['src', 'src/main/java/com/app']) });
  assert.ok(html.includes('Main.java') && html.includes('Util.java'));
  assert.ok(!html.includes('AppTest.java')); // src/test is still closed
  assert.ok(html.includes('b.txt ← a.txt')); // renames show where they came from
});

test('checkboxes: folders are all, none or some', () => {
  const root = Tree.build(FILES);
  const html = Tree.render(root, { expanded: new Set(['src']), checked: new Set([0]) });
  assert.match(html, /data-dir="src"[^>]*data-mixed="1"/);
  assert.match(html, /<input type="checkbox" class="tchk" data-dir="assets"[^>]*aria-label="Select folder assets">/);
  assert.ok(html.includes('1 selected'));
  assert.strictEqual(Tree.filesUnder(Tree.find(root, 'src')).sort().join(), '0,1,2');
});

test('names are escaped', () => {
  const html = Tree.render(Tree.build([{ path: 'x/<img src=a onerror=b>.txt', added: 1, deleted: 0 }]), { expanded: new Set(['x']) });
  assert.ok(!html.includes('<img'));
  assert.ok(html.includes('&lt;img'));
});

test('ten thousand files build and render quickly', () => {
  const many = [];
  for (let i = 0; i < 10000; i++) many.push({ path: 'pkg' + (i % 50) + '/sub' + (i % 7) + '/f' + i + '.txt', added: 1, deleted: 0 });
  const t0 = Date.now();
  const root = Tree.build(many);
  const html = Tree.render(root, { expanded: new Set(Tree.dirPaths(root)) });
  assert.ok(html.length > 100000);
  assert.ok(Date.now() - t0 < 1500, 'took ' + (Date.now() - t0) + ' ms');
});

test('folders named like Object members work', () => {
  const root = Tree.build([{ path: 'constructor/a.js' }, { path: 'src/toString/x.c' }, { path: '__proto__/y' },
    { path: 'hasOwnProperty/z/q.txt' }]);
  assert.strictEqual(root.count, 4);
  assert.strictEqual(Tree.filesUnder(Tree.find(root, '__proto__')).length, 1);
});
