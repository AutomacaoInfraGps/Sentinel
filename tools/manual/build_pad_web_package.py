"""Pacote isolado do mesmo executor PAD, sem copiar dados ou cofres do workspace."""
import argparse
import hashlib
from pathlib import Path
import tempfile
import shutil

from build_rigel_test_package import ROOT, build


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, default=ROOT / 'output/homologacao-pa')
    args = parser.parse_args()
    output = args.output.resolve()
    if output == ROOT / 'output' or not output.is_relative_to((ROOT / 'output').resolve()):
        raise ValueError('Use uma subpasta de output.')
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output, prefix='.montagem-') as temporary:
        _, archive = build(temporary, label='Sentinel-Homologacao-PA')
        target = output / archive.name
        if target.is_symlink():
            raise ValueError('Destino com redirecionamento.')
        shutil.copyfile(archive, target)
    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    (output / (target.name + '.sha256')).write_text(digest + '  ' + target.name + '\n', encoding='utf-8')
    print(target)
    print('SHA256:', digest)


if __name__ == '__main__':
    main()
