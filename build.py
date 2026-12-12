# -*- coding: utf-8 -*-
"""Build the .mtmod archive: compile py2.7 sources, ship only pyc, ZIP_STORED."""
import py_compile
import xml.etree.ElementTree as ET
import os
import shutil
import sys
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
BUILD = os.path.join(HERE, 'build')
VERSION = ET.parse(os.path.join(HERE, 'meta.xml')).findtext('version')
OUT_NAME = os.environ.get('OUT_NAME', 'ny.petraid')
ARCHIVE = os.path.join(HERE, '%s_%s.mtmod' % (OUT_NAME, VERSION))


def main():
    if os.path.isdir(BUILD):
        shutil.rmtree(BUILD)
    shutil.copytree(os.path.join(HERE, 'res'), os.path.join(BUILD, 'res'))
    shutil.copy(os.path.join(HERE, 'meta.xml'), os.path.join(BUILD, 'meta.xml'))

    for root, _, files in os.walk(os.path.join(BUILD, 'res')):
        for name in files:
            if name.endswith('.py'):
                path = os.path.join(root, name)
                virtual = os.path.relpath(path, BUILD).replace(os.sep, '/')
                py_compile.compile(path, dfile=virtual, doraise=True)
                os.remove(path)

    if os.path.isfile(ARCHIVE):
        os.remove(ARCHIVE)
    entries = []
    for root, _, files in os.walk(BUILD):
        for name in files:
            full = os.path.join(root, name)
            entries.append((full, os.path.relpath(full, BUILD).replace('\\', '/')))
    entries.sort(key=lambda item: item[1])
    archive = zipfile.ZipFile(ARCHIVE, 'w', zipfile.ZIP_STORED)
    try:
        for full, arcname in entries:
            archive.write(full, arcname)
    finally:
        archive.close()
    print('built %s (%d entries, %d bytes)' % (ARCHIVE, len(entries),
                                               os.path.getsize(ARCHIVE)))
    check = zipfile.ZipFile(ARCHIVE)
    try:
        bad = check.testzip()
        if bad:
            raise SystemExit('corrupt entry: %s' % bad)
        for name in check.namelist():
            print('  %s' % name)
    finally:
        check.close()


if __name__ == '__main__':
    sys.exit(main())
