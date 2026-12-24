import {test} from 'node:test';
import assert from 'node:assert/strict';
import {siteIndex} from '../src/server.ts';
import {validate} from '../src/marker.ts';
test('exact routing',()=>{
 assert.equal(siteIndex('site0.test:3000',2),0);
 assert.equal(siteIndex('site1.test',2),1);
 for(const host of ['site2.test','site00.test','site0.test.evil','bogus','']) assert.equal(siteIndex(host,2),-1);
});
test('response validation',()=>{
 assert.equal(validate('marker0','marker0'),true);
 assert.equal(validate('marker1','marker0'),false);
 assert.equal(validate('','marker0'),false);
});
