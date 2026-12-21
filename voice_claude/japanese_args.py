"""標準の引数解析の説明を日本語にそろえる。"""
import argparse


class Parser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        kwargs['add_help'] = False
        super().__init__(*args, **kwargs)
        self._positionals.title = '位置引数'
        self._optionals.title = 'オプション'
        self.add_argument('-h', '--help', action='help', help='使い方を表示して終了')

    def format_usage(self):
        return super().format_usage().replace('usage:', '使い方:')

    def format_help(self):
        return super().format_help().replace('usage:', '使い方:').replace('default:', '既定:')

    def error(self, message):
        self.print_usage()
        self.exit(2, f'引数の指定に誤りがあります: {message}\n')
