"""Bounded persistent index paths, splits, corrections and immutable old roots."""
import copy
import random

import pytest
from clawmetry.application_archive_index import OrderedPages,LEAF_LIMIT,BRANCH_LIMIT
from tests.test_application_archive_protocol import cipher


@pytest.fixture(scope='session',autouse=True)
def server():
    yield None


def test_persistent_splits_and_corrections_preserve_sorted_records():
    c,_=cipher();disk={};expected={};rng=random.Random(44)
    def load(partition):return disk.get(tuple(partition))
    keys=list(range(1000));rng.shuffle(keys)
    archive_objects={};old_root=None
    for begin in range(0,len(keys),50):
        tree=OrderedPages(['minute','test'],'index',load)
        for number in keys[begin:begin+50]:
            key=f'{number:08d}';expected[key]={'request':number};tree.set(key,expected[key])
        sealed=tree.seal(c,None)
        for directory in sealed['directories']:
            disk[tuple(directory['partition'])]={'body':directory['body'],'object_id':directory['object_id']}
        for obj in sealed['objects']:archive_objects[obj['object_id']]=obj['ciphertext']
        assert len(sealed['objects'])<30
        current=OrderedPages(['minute','test'],'index',load)
        rows,truncated=current.scan(limit=2000)
        assert not truncated and {row['key']:row['value'] for row in rows}==expected
        assert rows==sorted(rows,key=lambda row:row['key'])
        for value in disk.values():
            body=value['body']
            if body is None:continue
            assert len(body.get('entries',[]))<=LEAF_LIMIT
            assert len(body.get('children',[]))<=BRANCH_LIMIT
        if old_root is None:old_root=sealed['object_id']
    assert c.open('index',old_root,archive_objects[old_root],now=0)['data']['leaf'] is True
    tree=OrderedPages(['minute','test'],'index',load)
    for number in range(0,1000,3):
        tree.set(f'{number:08d}',None);expected.pop(f'{number:08d}')
    tree.set('00000005',{'request':'corrected'});expected['00000005']={'request':'corrected'}
    assert {row['key']:row['value'] for row in tree.scan(limit=2000)[0]}==expected
    assert tree.scan('00000010','00000020',limit=2)[1] is True


def test_small_change_rewrites_a_path_instead_of_entire_minute(monkeypatch):
    import clawmetry.application_archive_index as module
    monkeypatch.setattr(module,'LEAF_LIMIT',4)
    monkeypatch.setattr(module,'BRANCH_LIMIT',3)
    c,_=cipher();disk={}
    def load(partition):return copy.deepcopy(disk.get(tuple(partition)))
    tree=OrderedPages(['minute','test'],'index',load)
    for number in range(100):tree.set(f'{number:08d}',{'number':number})
    first=tree.seal(c,None)
    for directory in first['directories']:disk[tuple(directory['partition'])]=directory
    tree=OrderedPages(['minute','test'],'index',load)
    tree.set('00000050',{'number':'changed'})
    second=tree.seal(c,None)
    assert len(second['objects'])<10
    assert len(second['objects'])<len(first['objects'])//2
    rows,_=tree.scan('00000049','00000052')
    assert [r['value']['number'] for r in rows]==[49,'changed',51]


def test_variable_width_unicode_records_split_before_a_page_exceeds_crypto_budget():
    import json
    from clawmetry.application_archive_index import MAX_PAGE_BYTES
    c,_=cipher();disk={}
    tree=OrderedPages(['minute','wide'],'index',lambda partition:disk.get(tuple(partition)))
    for number in range(128):
        tree.set(f'{number:08d}',{'title':'🤖'*512,'conversation':'🤖'*1024,'model':'🤖'*256})
    sealed=tree.seal(c,None)
    assert len(sealed['objects'])>2
    for directory in sealed['directories']:
        assert len(json.dumps(directory['body'],ensure_ascii=True,separators=(',',':')).encode())<=MAX_PAGE_BYTES
    rows,truncated=tree.scan(limit=200)
    assert len(rows)==128 and not truncated


def test_skewed_record_widths_split_every_resulting_child_to_the_byte_limit():
    import json
    from clawmetry.application_archive_index import MAX_PAGE_BYTES
    c,_=cipher();tree=OrderedPages(['minute','skewed'],'index',lambda _:None)
    for number in range(100):tree.set('z'+f'{number:08d}',{'number':number})
    for number in range(25):tree.set('a'+f'{number:08d}',{'title':'🤖'*512,'conversation':'🤖'*1024,'model':'🤖'*256})
    sealed=tree.seal(c,None)
    assert len(tree.scan(limit=200)[0])==125
    assert all(len(json.dumps(d['body'],ensure_ascii=True,separators=(',',':')).encode())<=MAX_PAGE_BYTES for d in sealed['directories'])


def test_renewing_an_old_leaf_rewrites_its_ancestors_and_prunes_expired_records(monkeypatch):
    import clawmetry.application_archive_index as module
    monkeypatch.setattr(module,'LEAF_LIMIT',4)
    monkeypatch.setattr(module,'BRANCH_LIMIT',3)
    c,_=cipher();disk={}
    tree=OrderedPages(['requests','app','1'],'index',lambda p:disk.get(tuple(p)))
    for number in range(50):tree.set(f'{number:08d}',{'number':number,'expires_at':10 if number<2 else 1000})
    first=tree.seal(c,20)
    for directory in first['directories']:disk[tuple(directory['partition'])]=directory
    root=tree._node('root');path=['root']
    while not root['leaf']:
        part=root['children'][0]['page'];path.insert(0,part);root=tree._node(part)
    fresh=OrderedPages(['requests','app','1'],'index',lambda p:disk.get(tuple(p)))
    fresh.renew_path(path,30)
    renewed=fresh.seal(c,200)
    assert len(renewed['objects'])<=len(path)
    assert renewed['object_id']!=first['object_id']
    rows,_=fresh.scan(limit=100)
    assert [row['value']['number'] for row in rows]==list(range(2,50))
    assert {tuple(d['partition']) for d in renewed['directories']}<=set(disk)
