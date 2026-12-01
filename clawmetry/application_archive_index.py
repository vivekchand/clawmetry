"""Bounded copy-on-write ordered archive directories; no network or SQL here."""
from __future__ import annotations

from bisect import bisect_left
import copy
import json
import uuid
from clawmetry.application_archive_limits import ArchivePreparationBudgetError

LEAF_LIMIT = 128
BRANCH_LIMIT = 64
MAX_DEPTH = 16
MAX_PAGE_BYTES = 512 * 1024


class OrderedPages:
    """One sorted map with a stable logical root and immutable remote pages.

    load(partition) returns the last acknowledged local {body, object_id} or None.
    Only affected paths are materialized. Parent hashes are resolved bottom-up at
    seal time, after every mutation in this publication is known.
    """
    def __init__(self, prefix, kind, load):
        self.prefix=list(prefix)
        self.kind=kind
        self.load=load
        self.nodes={}
        self.dirty=set()
        self.removed=set()

    def _node(self, identity):
        if identity not in self.nodes:
            old=self.load(self.prefix+[identity])
            self.nodes[identity]=copy.deepcopy(old) if old else {'object_id':None,'body':{'leaf':True,'entries':[]}}
        return self.nodes[identity]['body']

    def _last(self, identity):
        node=self._node(identity)
        rows=node['entries'] if node['leaf'] else node['children']
        return rows[-1]['key'] if rows else ''

    def _ref(self, identity):
        return {'key':self._last(identity),'page':identity,'object_id':self.nodes[identity]['object_id']}

    def _mutate(self, identity, key, value, depth):
        if depth>MAX_DEPTH:
            raise ValueError('The archive index exceeds its supported depth.')
        node=self._node(identity)
        rows=node['entries'] if node['leaf'] else node['children']
        index=bisect_left([r['key'] for r in rows],key)
        if node['leaf']:
            if index<len(rows) and rows[index]['key']==key:
                rows.pop(index)
            if value is not None:
                rows.insert(index,{'key':key,'value':value})
        elif rows:
            index=min(index,len(rows)-1)
            child=rows[index]['page']
            replacements=self._mutate(child,key,value,depth+1)
            rows[index:index+1]=[self._ref(part) for part in replacements]
        elif value is not None:
            node.clear();node.update(leaf=True,entries=[{'key':key,'value':value}]);rows=node['entries']
        self.dirty.add(identity)
        if not rows and identity!='root':
            self.removed.add(identity)
            return []
        limit=LEAF_LIMIT if node['leaf'] else BRANCH_LIMIT
        field='entries' if node['leaf'] else 'children'
        def split(selected):
            encoded=len(json.dumps({'leaf':node['leaf'],field:selected},ensure_ascii=True,separators=(',',':'),allow_nan=False).encode())
            if len(selected)<=limit and encoded<=MAX_PAGE_BYTES-4096:return [selected]
            if len(selected)<2:raise ArchivePreparationBudgetError('One archive index record exceeds its page limit.')
            middle=len(selected)//2
            return split(selected[:middle])+split(selected[middle:])
        groups=split(rows)
        node[field]=groups[0]
        result=[identity]
        for group in groups[1:]:
            right=uuid.uuid4().hex
            self.nodes[right]={'object_id':None,'body':{'leaf':node['leaf'],field:group}}
            self.dirty.add(right);result.append(right)
        return result

    def set(self,key,value):
        if not isinstance(key,str) or not key or len(key)>4096:
            raise ValueError('Invalid ordered archive key.')
        if value is not None and not isinstance(value,dict):
            raise ValueError('Archive index records must be structured.')
        roots=self._mutate('root',key,value,0)
        if len(roots)>1:
            left=uuid.uuid4().hex
            self.nodes[left]=self.nodes['root']
            self.dirty.add(left)
            self.nodes['root']={'object_id':None,'body':{'leaf':False,'children':[self._ref(left)]+[self._ref(part) for part in roots[1:]]}}
            self.dirty.add('root')

    def empty(self):
        root=self._node('root')
        return not (root['entries'] if root['leaf'] else root['children'])

    def seal(self,cipher,expires_at,*,metadata=None):
        objects=[];directories=[];visiting=set();completed={}
        if metadata is not None:self.dirty.add('root')
        def visit(identity,depth=0):
            if identity in completed:return completed[identity]
            if identity in visiting or depth>MAX_DEPTH:
                raise ValueError('The archived directory contains a cycle or exceeds its depth.')
            node=self._node(identity)
            if identity not in self.dirty:
                return self.nodes[identity]['object_id']
            visiting.add(identity)
            body=copy.deepcopy(node)
            if identity=='root' and metadata is not None:body['metadata']=copy.deepcopy(metadata)
            if not body['leaf']:
                for child in body['children']:
                    if child['page'] in self.dirty:
                        child['object_id']=visit(child['page'],depth+1)
            obj=cipher.seal(self.kind,body,expires_at=expires_at)
            objects.append(obj)
            directories.append({'partition':self.prefix+[identity],'body':body,'object_id':obj['object_id']})
            completed[identity]=obj['object_id']
            visiting.remove(identity)
            return obj['object_id']
        root=visit('root')
        for identity in self.removed:
            directories.append({'partition':self.prefix+[identity],'body':None,'object_id':None})
        return {'object_id':root,'objects':objects,'directories':directories}

    def prune_key(self,key,now):
        identity='root'
        for _ in range(MAX_DEPTH+1):
            node=self._node(identity)
            if node['leaf']:
                expired=[row['key'] for row in node['entries'] if row['value'].get('expires_at') is not None and row['value']['expires_at']<=now]
                for old in expired:self.set(old,None)
                return
            if not node['children']:return
            index=bisect_left([row['key'] for row in node['children']],key)
            identity=node['children'][min(index,len(node['children'])-1)]['page']
        raise ValueError('The archive index exceeds its supported depth.')

    def renew_path(self,path,now):
        if not path or path[-1]!='root' or len(path)>MAX_DEPTH+1:
            raise ValueError('The archive renewal path is incomplete.')
        node=self._node(path[0])
        if self.kind=='index' and node['leaf']:
            expired=[row['key'] for row in node['entries'] if row['value'].get('expires_at') is not None and row['value']['expires_at']<=now]
            for key in expired:self.set(key,None)
        for identity in path:
            self._node(identity);self.dirty.add(identity)

    def discard(self):
        if not self.empty():
            raise ValueError('Only an empty archived index can be removed.')
        return [{'partition':self.prefix+[identity],'body':None,'object_id':None}
                for identity in sorted(self.dirty|self.removed|{'root'})]

    def scan(self,lower=None,upper=None,limit=1000):
        """Bounded reference reader for preparation/tests; browser mirrors format."""
        result=[];visited=set()
        def walk(identity,depth):
            if identity in visited or depth>MAX_DEPTH or len(visited)>4096:
                raise ValueError('The archive index could not be verified.')
            visited.add(identity)
            node=self._node(identity)
            if node['leaf']:
                for row in node['entries']:
                    if (lower is None or row['key']>=lower) and (upper is None or row['key']<upper):
                        result.append(copy.deepcopy(row))
                        if len(result)>limit:return
            else:
                previous=None
                for child in node['children']:
                    if lower is not None and child['key']<lower:
                        previous=child['key'];continue
                    if upper is not None and previous is not None and previous>=upper:break
                    walk(child['page'],depth+1)
                    if len(result)>limit:return
                    previous=child['key']
        walk('root',0)
        return result[:limit],len(result)>limit
