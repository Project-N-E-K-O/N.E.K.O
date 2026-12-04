import React from 'react';

type ChatErrorBoundaryProps = {
  // Changes on every host render. A caught error is cleared on the next host
  // render, so the chat window recovers once the offending data is gone instead
  // of staying blank.
  resetKey: number;
  children?: React.ReactNode;
};

type ChatErrorBoundaryState = {
  hasError: boolean;
  resetKey: number;
};

export default class ChatErrorBoundary extends React.Component<ChatErrorBoundaryProps, ChatErrorBoundaryState> {
  state: ChatErrorBoundaryState = { hasError: false, resetKey: this.props.resetKey };

  static getDerivedStateFromError(): Partial<ChatErrorBoundaryState> {
    return { hasError: true };
  }

  static getDerivedStateFromProps(
    props: ChatErrorBoundaryProps,
    state: ChatErrorBoundaryState,
  ): Partial<ChatErrorBoundaryState> | null {
    if (props.resetKey === state.resetKey) return null;
    return { hasError: false, resetKey: props.resetKey };
  }

  // Error name last reported, kept until a render succeeds again, so an error
  // that repeats on every host render (e.g. while a reply streams) warns once
  // while a different error is still reported.
  private reportedErrorName: string | null = null;

  componentDidCatch(error: unknown) {
    // Error name only: messages of render errors can quote chat content.
    const name = error instanceof Error ? error.name : typeof error;
    if (this.reportedErrorName === name) return;
    this.reportedErrorName = name;
    console.warn('[neko-chat] chat window render failed; showing nothing until the next update', { error: name });
  }

  componentDidMount() {
    if (!this.state.hasError) this.reportedErrorName = null;
  }

  componentDidUpdate() {
    if (!this.state.hasError) this.reportedErrorName = null;
  }

  render() {
    return this.state.hasError ? null : this.props.children;
  }
}
