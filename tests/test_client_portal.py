from test_client_analytics import setup, ADMIN


def test_portal_shell_and_security_headers(setup):
    c,*_=setup
    r=c.get('/client')
    assert r.status_code==200 and '/static/client.js' in r.text
    assert r.headers['cache-control']=='no-store'
    assert "script-src 'self'" in r.headers['content-security-policy']
    assert r.headers['x-frame-options']=='DENY'
    assert 'Administrator console' in r.text
    assert '/client' in c.get('/').text


def test_assets_and_auth_boundary(setup):
    c,_,aid,h,other,oh=setup
    for path in ('/static/client.js','/static/client.css'):
        assert c.get(path).status_code==200
    for path in ('/v1/analytics/usage','/v1/recommendations','/v1/notifications','/v1/reports','/v1/reports/settings','/v1/notifications/settings'):
        assert c.get(path).status_code==401
        assert c.get(path,headers=ADMIN).status_code==401
        assert c.get(path,headers=h).status_code==200
    assert c.get('/v1/analytics/usage',headers=h).json()['app_id']==aid
    assert c.get('/v1/analytics/usage',headers=oh).json()['app_id']==other
    assert c.get('/admin/apps',headers=h).status_code==401
