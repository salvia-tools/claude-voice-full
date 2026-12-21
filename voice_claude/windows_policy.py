"""Windows のアプリ制御の状態と、利用者向けの失敗理由。"""
import os
import re


def state():
    if os.name != 'nt':
        return '対象外'
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r'SYSTEM\CurrentControlSet\Control\CI\Policy') as key:
            value = winreg.QueryValueEx(key, 'VerifiedAndReputablePolicyState')[0]
        return {0: 'オフ', 1: 'オン', 2: '評価モード'}.get(value, '不明')
    except OSError:
        return '不明'


def explain(output):
    if os.name != 'nt' or not any(s in output for s in ('4551', 'アプリケーション制御ポリシー', 'Could not load this library')):
        return ''
    names = re.findall(r'[\w.-]+\.(?:dll|pyd)', output, re.I)
    name = names[-1] if names else 'ファイル名はログを参照'
    return (f'Windows のスマート アプリ コントロールが、PyTorch の部品 ({name}) を止めました。'
            '署名の無い DLL を止める仕組みです。'
            '案内: voice_claude\\Windows手順書.md の「スマート アプリ コントロール」の節')
