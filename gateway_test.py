import requests, json, time
BASE='http://127.0.0.1:8000/api/jarvis/gateway'
# create session
sess = requests.post(f'{BASE}/session')
print('session status', sess.status_code)
print('session body', sess.text)
if sess.status_code!=200:
    raise SystemExit('session failed')
token = sess.json()['token']
headers = {'Authorization': f'Bearer {token}'}
# search for playwright tools
search = requests.post(BASE, json={"operation":"search","arguments":{"query":"playwright"}}, headers=headers)
print('search status', search.status_code)
print('search body', search.text)
# external_action: open youtube (should select playwright tool)
ext = requests.post(BASE, json={"operation":"external_action","arguments":{"request":"open youtube"}}, headers=headers)
print('external_action status', ext.status_code)
print('external_action body', ext.text)
headers = {'Authorization': f'Bearer {token}'}
headers = {'Authorization': f'Bearer {token}'}
headers = {'Authorization': f'Bearer {token}'}
# search for playwright tools
search = requests.post(BASE, json={"operation":"search","arguments":{"query":"playwright"}}, headers=headers)
print('search status', search.status_code)
print('search body', search.text)
# external_action: open youtube (should select playwright tool)
ext = requests.post(BASE, json={"operation":"external_action","arguments":{"request":"open youtube"}}, headers=headers)
print('external_action status', ext.status_code)
print('external_action body', ext.text)
