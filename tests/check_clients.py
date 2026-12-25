"""Offline tests for packaged Public BMI clients. Needs Node 18+ and Python 3.10+."""
import zipfile, json, subprocess, tempfile
from pathlib import Path
root=Path(__file__).resolve().parents[1]
directory=root/'integrations'
url="https://multi-ai.blaqblda-ai.com/mcp"
def verify():
    for name,key in [('antigravity','serverUrl'),('claude-remote','url')]:
        config=json.loads((directory/f'blaq-multi-ai-{name}.json').read_text())['mcpServers']['blaq-multi-ai']
        assert config[key]==url and 'headers' not in config
        if name=='antigravity':assert 'httpUrl' not in config
        else:assert config['type']=='http'
    for name in ['gemini','public']:
        with zipfile.ZipFile(directory/f'blaq-multi-ai-{name}.zip') as z:
            assert z.testzip() is None
            route=z.read('skills/bmi-workspace-routing/SKILL.md').decode()
            assert 'workspace_setup_status' in route and 'compound.resume' in route and 'stop without repeating' in route
            if name=='gemini':
                for path in ['gemini-extension.json','.gemini-plugin/plugin.json']:
                    obj=json.loads(z.read(path))
                    assert obj['version']=='0.8.60'
                    for item in obj['mcpServers'].values():
                        assert item['httpUrl']==url and not item.get('trust') and 'headers' not in item
            else:
                for path in ['mcp.json','.mcp.json']:
                    item=json.loads(z.read(path))['mcpServers']['bmi-public']
                    assert item['url']==url and item['type']=='streamable-http'
                    auth=item['extensions']['com.openai']['auth']
                    assert auth['type']=='oauth' and auth['defaultScopes']==['project.access.review','offline_access']
                assert json.loads(z.read('plugin.json'))['version']=='1.8.60'
    with zipfile.ZipFile(directory/'blaq-multi-ai.mcpb') as z, tempfile.TemporaryDirectory() as tmp:
        assert z.testzip() is None
        mf=json.loads(z.read('manifest.json'))
        assert mf['version']=='0.8.60' and mf['user_config']['bmi_token']['sensitive']
        target=Path(tmp)/'index.mjs'
        target.write_bytes(z.read(mf['server']['entry_point']))
        subprocess.run(['node',str(root/'tests/transport.cjs'),str(target)],check=True)
    print('All four packaged client configurations verified offline.')
if __name__=='__main__':verify()
