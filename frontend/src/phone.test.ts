import { describe, expect, test } from 'bun:test';
import { columnLetter, suggestedColumns } from './phone';

describe('phone column selection', () => {
  test('only suggests owner columns, leaving generic and agent phones for manual selection', () => {
    expect(suggestedColumns(['电话','手机号','经纪人电话','业主联系方式','房东电话','维护人业主电话'])).toEqual([4,5]);
  });
  test('preserves duplicate header positions beyond Z', () => {
    expect(suggestedColumns(['业主电话','业主电话'])).toEqual([1,2]);
    expect(columnLetter(1)).toBe('A');
    expect(columnLetter(27)).toBe('AA');
    expect(columnLetter(512)).toBe('SR');
  });
});
