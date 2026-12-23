/** A page that fails must not take the others with it: without this, React removes the whole app. */
import { Component, type ReactNode } from "react";

export class Boundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false };

  static getDerivedStateFromError() {
    return { failed: true };
  }

  render() {
    if (!this.state.failed) return this.props.children;
    return (
      <div className="empty" role="alert">
        <p>This page has stopped working.</p>
        <button className="btn" onClick={() => this.setState({ failed: false })}>Open it again</button>
      </div>
    );
  }
}
