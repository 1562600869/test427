#!/usr/bin/env python3
"""
i18n 资源管理工具
支持 JSON / Java Properties / PO 三种格式
子命令: check / merge / export / stats
仅使用 Python 标准库
"""

import argparse
import json
import os
import re
import sys


# =============================================================================
# 占位符提取
# =============================================================================

BRACE_RE = re.compile(r'\{[^}]*\}')
PRINTF_RE = re.compile(r'%(?:\d+\$)?[diouxXeEfFgGaAcspn%]')

PLACEHOLDER_RE = re.compile(r'(\{[^}]*\})|(%(?:\d+\$)?[diouxXeEfFgGaAcspn%])')


def extract_placeholders(text):
    """提取文本中的占位符，返回去重后的占位符列表（排序）。"""
    if text is None:
        return []
    result = set()
    for m in PLACEHOLDER_RE.finditer(text):
        result.add(m.group(0))
    return sorted(result)


# =============================================================================
# 通用嵌套展开 / 重建
# =============================================================================

def flatten_dict(d, parent_key='', sep='.'):
    r"""将嵌套字典展平为 a.b.c 形式，键名中的 . 转义为 \.。"""
    items = []
    if not isinstance(d, dict):
        return {parent_key: d} if parent_key else {}
    for k, v in d.items():
        escaped_k = k.replace('\\', '\\\\').replace(sep, '\\' + sep)
        new_key = f"{parent_key}{sep}{escaped_k}" if parent_key else escaped_k
        if isinstance(v, dict):
            items.extend(flatten_dict(v, new_key, sep).items())
        elif isinstance(v, list):
            items.append((new_key, v))
        else:
            items.append((new_key, v))
    return dict(items)


def _split_escaped(s, sep='.'):
    """按 sep 分割 s，但忽略被 \\ 转义的 sep。"""
    parts = []
    buf = []
    i = 0
    while i < len(s):
        if s[i] == '\\' and i + 1 < len(s):
            if s[i + 1] == sep:
                buf.append(sep)
                i += 2
                continue
            elif s[i + 1] == '\\':
                buf.append('\\\\')
                i += 2
                continue
        if s[i] == sep:
            parts.append(''.join(buf))
            buf = []
            i += 1
        else:
            buf.append(s[i])
            i += 1
    parts.append(''.join(buf))
    return parts


def unflatten_dict(d, sep='.'):
    """将 a.b.c 形式的扁平字典重建为嵌套字典，\\. 视为键名字面点号。"""
    result = {}
    for k, v in d.items():
        keys = _split_escaped(k, sep)
        keys = [key.replace('\\\\', '\\') for key in keys]
        cur = result
        for key in keys[:-1]:
            if key not in cur:
                cur[key] = {}
            elif not isinstance(cur[key], dict):
                cur[key] = {}
            cur = cur[key]
        cur[keys[-1]] = v
    return result


# =============================================================================
# JSON 格式
# =============================================================================

def parse_json_file(path):
    with open(path, 'r', encoding='utf-8') as f:
        data = json.load(f)
    return flatten_dict(data)


def write_json_file(path, flat):
    nested = unflatten_dict(flat)
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(nested, f, ensure_ascii=False, indent=2)
        f.write('\n')


# =============================================================================
# Properties 格式
# =============================================================================

def _unescape_prop_value(s):
    """对 value 中的 \n \t \\ = : 等转义进行还原。"""
    result = []
    i = 0
    while i < len(s):
        ch = s[i]
        if ch == '\\' and i + 1 < len(s):
            nxt = s[i + 1]
            if nxt == 'n':
                result.append('\n')
            elif nxt == 't':
                result.append('\t')
            elif nxt == 'r':
                result.append('\r')
            elif nxt == '\\':
                result.append('\\')
            elif nxt in ('=', ':'):
                result.append(nxt)
            elif nxt in ('\n', '\r'):
                result.append('')
                # 续行符
                pass
            else:
                result.append(nxt)
            i += 2
        else:
            result.append(ch)
            i += 1
    return ''.join(result)


def parse_properties_file(path):
    """解析 Java .properties 文件，支持续行符 \\，续行后去前导空白。"""
    raw = {}
    with open(path, 'r', encoding='utf-8', errors='replace') as f:
        lines = f.readlines()

    merged = []
    i = 0
    while i < len(lines):
        line = lines[i].rstrip('\n').rstrip('\r')
        if line.endswith('\\'):
            buf = line[:-1]
            i += 1
            while i < len(lines):
                nxt = lines[i].rstrip('\n').rstrip('\r')
                buf += nxt.lstrip()
                i += 1
                if not nxt.endswith('\\'):
                    break
                buf = buf[:-1]
            merged.append(buf)
        else:
            merged.append(line)
            i += 1

    for line in merged:
        s = line.strip()
        if not s or s.startswith('#') or s.startswith('!'):
            continue
        # 寻找第一个 = 或 :
        sep_idx = -1
        for idx, ch in enumerate(s):
            if ch in ('=', ':'):
                sep_idx = idx
                break
        if sep_idx == -1:
            key = s.strip()
            value = ''
        else:
            key = s[:sep_idx].strip()
            value = s[sep_idx + 1:].lstrip()
        key = _unescape_prop_value(key)
        value = _unescape_prop_value(value)
        raw[key] = value
    return raw


def _escape_prop_value(s):
    s = s.replace('\\', '\\\\')
    s = s.replace('\n', '\\n')
    s = s.replace('\r', '\\r')
    s = s.replace('\t', '\\t')
    return s


def write_properties_file(path, flat):
    with open(path, 'w', encoding='utf-8') as f:
        for k, v in flat.items():
            key = _escape_prop_value(k).replace('=', '\\=').replace(':', '\\:')
            value = _escape_prop_value(str(v) if v is not None else '')
            f.write(f"{key}={value}\n")


# =============================================================================
# PO 格式
# =============================================================================

_PO_ENTRY_RE = re.compile(r'^\s*(?:msgid|msgctxt)')


def parse_po_file(path):
    """解析 PO 文件。返回 {msgid: msgstr}。"""
    with open(path, 'r', encoding='utf-8') as f:
        content = f.read()

    result = {}

    # 将多行合并为单个 msgid / msgstr 字符串
    entries = re.split(r'\n(?=\s*(?:msgid|msgctxt))', content)

    def _join_strings(block):
        """从 block 中取出连续的 "..." """
        parts = re.findall(r'("(?:\\.|[^"\\])*")', block)
        if not parts:
            return ''
        combined = ''.join(p[1:-1] for p in parts)
        # 转义还原
        combined = (combined
                     .replace('\\n', '\n')
                     .replace('\\t', '\t')
                     .replace('\\"', '"')
                     .replace('\\\\', '\\'))
        return combined

    for entry in entries:
        entry = entry.strip()
        if not entry:
            continue
        if not entry.startswith('msgid'):
            continue
        # 提取 msgid
        midx = entry.find('msgid')
        mstrx = entry.find('msgstr', midx)
        if mstrx == -1:
            continue
        msgid_block = entry[midx:mstrx]
        msgstr_block = entry[mstrx:]
        msgid = _join_strings(msgid_block)
        msgstr = _join_strings(msgstr_block)
        if msgid == '':
            continue
        result[msgid] = msgstr
    return result


def _escape_po_string(s):
    s = s.replace('\\', '\\\\')
    s = s.replace('"', '\\"')
    s = s.replace('\n', '\\n')
    s = s.replace('\t', '\\t')
    return s


def _po_write_parts(s):
    """将字符串拆成 PO 格式的多字符串。"""
    escaped = _escape_po_string(s)
    if '\n' in s:
        # 多行
        lines = escaped.split('\n')
        out = ['""']
        for i, ln in enumerate(lines):
            if i == len(lines) - 1:
                out.append(f'"{ln}"')
            else:
                out.append(f'"{ln}\\n"')
        return '\n'.join(out)
    else:
        return f'"{escaped}"'


def write_po_file(path, flat):
    with open(path, 'w', encoding='utf-8') as f:
        f.write('# Auto-generated by i18n.py\n')
        f.write('msgid ""\n')
        f.write('msgstr ""\n')
        f.write('"Content-Type: text/plain; charset=UTF-8\\\\n"\n\n')
        for k, v in flat.items():
            value = v if v is not None else ''
            f.write(f'msgid {_po_write_parts(k)}\n')
            f.write(f'msgstr {_po_write_parts(value)}\n\n')


# =============================================================================
# 格式路由
# =============================================================================

def detect_format(path):
    ext = os.path.splitext(path)[1].lower()
    if ext == '.json':
        return 'json'
    elif ext == '.properties':
        return 'properties'
    elif ext == '.po':
        return 'po'
    else:
        return 'json'


def load_file(path, fmt=None):
    if fmt is None:
        fmt = detect_format(path)
    if fmt == 'json':
        return parse_json_file(path)
    elif fmt == 'properties':
        return parse_properties_file(path)
    elif fmt == 'po':
        return parse_po_file(path)
    else:
        raise ValueError(f"不支持的格式: {fmt}")


def write_file(path, flat, fmt=None):
    if fmt is None:
        fmt = detect_format(path)
    if fmt == 'json':
        write_json_file(path, flat)
    elif fmt == 'properties':
        write_properties_file(path, flat)
    elif fmt == 'po':
        write_po_file(path, flat)
    else:
        raise ValueError(f"不支持的格式: {fmt}")


# =============================================================================
# 子命令
# =============================================================================

def cmd_check(args):
    base = load_file(args.base, args.base_format)
    target = load_file(args.target, args.target_format)

    base_keys = set(base.keys())
    target_keys = set(target.keys())

    missing = base_keys - target_keys
    extra = target_keys - base_keys
    empty = {k for k in base_keys & target_keys if not target.get(k)}

    placeholder_issues = []
    for k in base_keys & target_keys:
        bv = base[k]
        tv = target[k]
        if not bv or not tv:
            continue
        bp = extract_placeholders(bv)
        tp = extract_placeholders(tv)
        if bp != tp:
            placeholder_issues.append((k, bp, tp))

    print(f"基准文件: {args.base}  ({len(base_keys)} keys)")
    print(f"目标文件: {args.target}  ({len(target_keys)} keys)")
    print()

    if missing:
        print(f"[缺失] {len(missing)} 个 key:")
        for k in sorted(missing):
            print(f"  - {k}")
    if extra:
        print(f"[多余] {len(extra)} 个 key:")
        for k in sorted(extra):
            print(f"  - {k}")
    if empty:
        print(f"[空值] {len(empty)} 个 key:")
        for k in sorted(empty):
            print(f"  - {k}")
    if placeholder_issues:
        print(f"[占位符不一致] {len(placeholder_issues)} 个 key:")
        for k, bp, tp in placeholder_issues:
            print(f"  - {k}: 源 {bp}  目标 {tp}")

    if not missing and not extra and not empty and not placeholder_issues:
        print("✓ 没有发现问题")

    return 0


def cmd_merge(args):
    base = load_file(args.base, args.base_format)
    target = load_file(args.target, args.target_format)

    new = dict(target)
    added = []
    for k, v in base.items():
        if k not in target:
            new[k] = args.untranslated_marker if args.untranslated_marker is not None else ''
            added.append(k)
        elif not target[k]:
            new[k] = args.untranslated_marker if args.untranslated_marker is not None else target[k]

    write_file(args.target, new, args.target_format)

    print(f"合并完成，新增 {len(added)} 个 key:")
    for k in sorted(added):
        print(f"  + {k}")
    print(f"已写入: {args.target}")
    return 0


def cmd_export(args):
    flat = load_file(args.input, args.input_format)
    output = args.output or (os.path.splitext(args.input)[0] + '.' + args.format)
    write_file(output, flat, args.format)
    print(f"已导出 {len(flat)} 条记录到: {output}")
    return 0


def cmd_stats(args):
    if args.base:
        base = load_file(args.base, args.base_format)
        base_keys = set(base.keys())
    else:
        base_keys = None

    marker = args.untranslated_marker or 'UNTRANSLATED'

    def _is_translated(v):
        return bool(v) and v != marker

    for t in args.targets:
        target = load_file(t, args.target_format)
        total = len(target)
        translated = sum(1 for v in target.values() if _is_translated(v))
        if base_keys is not None:
            common = base_keys & set(target.keys())
            translated_in_base = sum(1 for k in common if _is_translated(target.get(k)))
            pct = (translated_in_base / len(base_keys) * 100) if base_keys else 0
            print(f"{t}: 总 key {total}  已翻译 {translated_in_base}/{len(base_keys)}  完成度 {pct:.1f}%")
        else:
            pct = (translated / total * 100) if total else 0
            print(f"{t}: 总 key {total}  已翻译 {translated}/{total}  完成度 {pct:.1f}%")
    return 0


# =============================================================================
# 命令行入口
# =============================================================================

def build_parser():
    parser = argparse.ArgumentParser(
        prog='i18n',
        description='多语言本地化资源管理工具 (JSON / Properties / PO)',
    )
    sub = parser.add_subparsers(dest='command', required=True)

    # check
    p_check = sub.add_parser('check', help='对比基准与目标，找出缺失/多余/空值/占位符不一致')
    p_check.add_argument('--base', required=True, help='基准语言文件')
    p_check.add_argument('--target', required=True, help='目标语言文件')
    p_check.add_argument('--base-format', choices=['json', 'properties', 'po'])
    p_check.add_argument('--target-format', choices=['json', 'properties', 'po'])
    p_check.set_defaults(func=cmd_check)

    # merge
    p_merge = sub.add_parser('merge', help='将新 key 从基准合并到目标文件')
    p_merge.add_argument('--base', required=True)
    p_merge.add_argument('--target', required=True)
    p_merge.add_argument('--base-format', choices=['json', 'properties', 'po'])
    p_merge.add_argument('--target-format', choices=['json', 'properties', 'po'])
    p_merge.add_argument('--untranslated-marker', default='UNTRANSLATED',
                          help='未翻译占位符，默认 UNTRANSLATED')
    p_merge.set_defaults(func=cmd_merge)

    # export
    p_export = sub.add_parser('export', help='将资源文件统一导出为指定格式')
    p_export.add_argument('--input', required=True, help='输入文件')
    p_export.add_argument('--output', help='输出文件，默认按输入名更改扩展名')
    p_export.add_argument('--format', required=True, choices=['json', 'properties', 'po'])
    p_export.add_argument('--input-format', choices=['json', 'properties', 'po'])
    p_export.set_defaults(func=cmd_export)

    # stats
    p_stats = sub.add_parser('stats', help='显示各语言完成度')
    p_stats.add_argument('targets', nargs='+', help='目标语言文件列表')
    p_stats.add_argument('--base', help='基准语言文件（可选）')
    p_stats.add_argument('--base-format', choices=['json', 'properties', 'po'])
    p_stats.add_argument('--target-format', choices=['json', 'properties', 'po'])
    p_stats.add_argument('--untranslated-marker', default='UNTRANSLATED',
                          help='未翻译占位符，默认 UNTRANSLATED')
    p_stats.set_defaults(func=cmd_stats)

    return parser


def main():
    parser = build_parser()
    args = parser.parse_args()
    sys.exit(args.func(args) or 0)


if __name__ == '__main__':
    main()
