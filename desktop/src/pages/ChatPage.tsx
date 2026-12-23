export default function ChatPage({ active }: { active: boolean }) {
  return <div className="page" data-active={active}><header><h1>Chat</h1></header></div>;
}
