// Execute only snippets generated from the trusted local build and fixed fixtures.
import { execFileSync } from 'node:child_process';

const fixtures = [
  ['', 'x'], ['—', 'x'], ['x'.repeat(4096), 'x'], ['🙂'.repeat(1024), 'x'],
  [' '.repeat(4085)+'DEMO-123456', 'DEMO-[0-9]{6}\\b'],
  ['DEMO-1234567', 'DEMO-[0-9]{6}\\b'], ['aBAbA', 'aba'],
  ['A\0B\0', '\\x00'], ['\ufeffDEMO-123456😀', 'DEMO-[0-9]{6}'],
  ['한글 𝄞🙂', '\\xED'], ['x\u2028x\u2029x', 'x'],
  ['\u2066abc\u2069\n\t"\\', 'abc'], ['a\n\nb', '\\n'], ['é'.repeat(2048), '\\xC3'],
  ['\n'.repeat(4096), 'Q'], ['\\n\\t\\x22', '\\\\n'],
  ['\ue119\u0085\b\f\t\n\u0001q', 'q'], ['a'.repeat(4096), 'a{1,32}'],
  ['tag a.+[1]', 'A.+[1]', true], ['tag A.+[1] a.+[1]', 'A.+[1]', true], ['한🙂한🙂', '한🙂', true],
  ['\\d+ 123', '\\d+', true], ['🙂'.repeat(64), '🙂'.repeat(64), true],
  ['ababaaba', 'aba', true], [' A    B  ', '  ', true],
  ['[ID] [id]', '[ID]', true], ['a\0b\0', '\0', true],
  ['é e\u0301 É', 'é', true], ['(.+?)|^$\\{}*#', '(.+?)|^$\\{}*#', true],
];

export async function checkSnippets(page, python) {
  const rows = await page.evaluate(fixtures => {
    const el = id => document.getElementById(id);
    const rows = [];
    el('hex').checked = true;
    for (const [index, [text, rule, literal=false]] of fixtures.entries()) {
      el('literal').checked = literal;
      el('field').value = text;
      el('rule').value = rule;
      for (const mode of ['Remove', 'Replace', 'Block']) {
        for (const width of [1, 4, 8, 16, 32, 256]) {
          el('mode').value = mode;
          el('size').value = width;
          el('mode').dispatchEvent(new Event('input'));
          const label = [index, mode, width].join(' ');
          if (el('err').textContent || el('copy').disabled) throw Error(label+' stopped');
          if (document.documentElement.scrollWidth > innerWidth) throw Error(label+' overflow');
          rows.push({index, mode, width, code:el('code').value, stage:el('stage').textContent,
            sent:el('sent').textContent, hex:el('out').textContent});
        }
      }
    }
    return rows;
  }, fixtures);
  // One interpreter, fresh globals and a binary stdout capture for each example.
  execFileSync(python, ['-I', '-c', `
import contextlib, io, json, sys
fixtures, rows = json.load(sys.stdin)
assert len(rows) == len(fixtures) * 3 * 6
def replace_groups(source, target, marker):
    # Merge overlapping occurrences only. Adjacent matches keep separate markers.
    result = bytearray()
    end = 0
    start = source.find(target)
    while start != -1:
        if start >= end:
            result.extend(source[end:start])
            result.extend(marker)
        end = start + len(target)
        start = source.find(target, start + 1)
    result.extend(source[end:])
    return bytes(result)

for row in rows:
    i, mode, width = row["index"], row["mode"], row["width"]
    label = (i, mode, width)
    source = fixtures[i][0].encode()
    scope = {}
    with io.TextIOWrapper(io.BytesIO(), encoding="utf-8") as output:
        with contextlib.redirect_stdout(output):
            exec(row["code"], scope)
        output.flush()
        result = output.buffer.getvalue()
    assert scope["data"] == source and scope["size"] == width, label
    if mode == "Block":
        assert scope["sent"] in ([], [source]), label
        assert result == (row["stage"]+" "+row["sent"]+" bytes sent\\n").encode(), label
        result = b"".join(scope["sent"])
    if len(fixtures[i]) == 3:
        target = fixtures[i][1].encode()
        if mode == "Block":
            assert scope["sent"] == ([] if target in source else [source]), label
        else:
            assert result == replace_groups(source, target, b"[ID]" if mode == "Replace" else b""), label
    assert str(len(result)) == row["sent"] and result.hex(" ") == row["hex"], label
`], {input:JSON.stringify([fixtures, rows])});
  console.log(rows.length, 'generated Python examples matched rendered bytes');
}
