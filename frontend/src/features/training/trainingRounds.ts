export function hasTrainingRounds(trainingType: string | undefined): boolean {
  const normalized = trainingType?.normalize('NFKC').replace(/\s/g, '')
  return ['동원훈련II형', '동원훈련2형', '동미참훈련', '기본훈련',
    '작계훈련', '작계훈련(전·후반기)', '학생예비군'].includes(normalized ?? '')
}
