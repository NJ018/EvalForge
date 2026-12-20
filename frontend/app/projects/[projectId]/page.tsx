import ProjectEvaluation from "./project-evaluation";

export default async function ProjectPage({ params }: { params: Promise<{ projectId: string }> }) {
  const { projectId } = await params;
  return <ProjectEvaluation projectId={projectId} />;
}
