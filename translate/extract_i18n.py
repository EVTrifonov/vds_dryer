#!/usr/bin/env python3
import ast
import csv
import glob
import os
import re
import sys

TRANSLATE_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(TRANSLATE_DIR)
SRC_FILE = os.path.join(ROOT, 'vds_dryer.py')

FMT_RE = re.compile(r'%%|%[-+#0 ]*(?:\d+|\*)?(?:\.(?:\d+|\*))?[hlL]?[diouxXeEfFgGcrs]')

def get_placeholders(text):
    return [m.group(0) for m in FMT_RE.finditer(text) if m.group(0) != '%%']

def has_lone_percent(text):
    cleaned = FMT_RE.sub('', text)
    return '%' in cleaned

def extract_keys(filepath):
    with open(filepath, 'r', encoding='utf-8') as f:
        tree = ast.parse(f.read(), filename=filepath)

    keys = []
    seen = set()

    def add_key(value):
        value = value.replace('\n', '\\n')
        if value and value not in seen:
            seen.add(value)
            keys.append(value)

    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            is_self_call = (
                isinstance(node.func.value, ast.Name)
                and node.func.value.id == 'self'
            )

            if is_self_call and node.func.attr == '_' and node.args:
                arg0 = node.args[0]
                if isinstance(arg0, ast.Constant) and isinstance(arg0.value, str):
                    add_key(arg0.value)
            elif is_self_call and node.func.attr == '_simple_uart_cmd':
                # The helper receives translation keys at call sites:
                # (gcmd, command, success key, error key, ...).
                for index in (2, 3):
                    if len(node.args) > index:
                        value = node.args[index]
                        if isinstance(value, ast.Constant) and isinstance(value.value, str):
                            add_key(value.value)
            elif is_self_call and node.func.attr == '_simple_chamber_cmd':
                # (gcmd, command format, success key).
                if len(node.args) > 2:
                    value = node.args[2]
                    if isinstance(value, ast.Constant) and isinstance(value.value, str):
                        add_key(value.value)
    return keys

def update_csv(csv_path, keys):
    existing = {}
    if os.path.isfile(csv_path):
        with open(csv_path, 'r', encoding='utf-8') as f:
            for row in csv.reader(f, delimiter=';'):
                if len(row) >= 2 and row[0]:
                    existing[row[0]] = row[1]

    missing = []
    bad_fmt = []

    with open(csv_path, 'w', encoding='utf-8', newline='') as f:
        writer = csv.writer(f, delimiter=';', lineterminator='\n')
        for k in keys:
            tr = existing.get(k, '')
            if not tr:
                missing.append(k)
            else:
                src_ph = get_placeholders(k)
                dst_ph = get_placeholders(tr)
                if src_ph != dst_ph:
                    bad_fmt.append((k, tr, "expected %s, got %s" % (src_ph, dst_ph)))
                elif has_lone_percent(tr):
                    bad_fmt.append((k, tr, "unescaped single '%' (use '%%')"))
            writer.writerow([k, tr])

    return missing, bad_fmt


if __name__ == '__main__':
    keys = extract_keys(SRC_FILE)
    csv_files = [
        p for p in glob.glob(os.path.join(TRANSLATE_DIR, '*.csv'))
        if os.path.basename(p).lower() != 'en.csv'
    ]
    if not csv_files:
        csv_files = [os.path.join(TRANSLATE_DIR, 'ru.csv')]

    has_errors = False
    for path in sorted(csv_files):
        name = os.path.basename(path)
        missing, bad_fmt = update_csv(path, keys)
        translated = len(keys) - len(missing)
        print("%s: %d/%d translated" % (name, translated, len(keys)))

        if missing:
            has_errors = True
            print("  Missing translations in %s:" % name)
            for k in missing:
                print("    - %s" % k)

        if bad_fmt:
            has_errors = True
            print("  Format specifier errors in %s:" % name)
            for k, tr, reason in bad_fmt:
                print("    - [%s] %s -> %s" % (reason, k, tr))

    sys.exit(1 if has_errors else 0)
