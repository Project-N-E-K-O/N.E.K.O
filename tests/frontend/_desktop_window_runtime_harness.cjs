'use strict';

class FakeClassList {
  constructor() {
    this.values = new Set();
  }

  add(...names) {
    names.forEach((name) => this.values.add(name));
  }

  remove(...names) {
    names.forEach((name) => this.values.delete(name));
  }

  contains(name) {
    return this.values.has(name);
  }

  toggle(name, force) {
    const active = force === undefined ? !this.values.has(name) : !!force;
    if (active) this.values.add(name);
    else this.values.delete(name);
    return active;
  }
}

function createStyle(initial = {}) {
  return Object.assign(
    {
      setProperty(name, value) {
        this[name] = String(value);
      },
      removeProperty(name) {
        delete this[name];
      },
      getPropertyValue(name) {
        return this[name] || '';
      },
    },
    initial,
  );
}

function sensingResult(overrides = {}) {
  return Object.assign(
    {
      ok: true,
      supported: true,
      platform: 'win32',
      currentWorkArea: { x: 0, y: 0, width: 1200, height: 800 },
      displays: [{ id: 1, workArea: { x: 0, y: 0, width: 1200, height: 800 } }],
      windows: [],
    },
    overrides,
  );
}

module.exports = {
  FakeClassList,
  createStyle,
  sensingResult,
};
